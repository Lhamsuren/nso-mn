"""Read-only MCP tools for Mongolia's NSO catalogue."""

import argparse
import json
import logging
import os
import sys
import time
from collections import OrderedDict
from contextlib import contextmanager
from threading import BoundedSemaphore, Lock
from typing import Any, Callable, Iterator, Literal, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from . import __version__
from .client import Client, _time_axis
from .errors import NotFoundError, NSOError, QueryTooLargeError, SelectionError

Lang = Literal["mn", "en"]
server = MCPServer("nso-mn", version=__version__,
                   website_url="https://github.com/Lhamsuren/nso-mn")
_hints = ToolAnnotations(readOnlyHint=True, idempotentHint=True)
_clients = {"mn": Client(), "en": Client("en")}
_lock = Lock()
_GATE_SIZE = 9
_LOCK_TIMEOUT = 15
_HOSTED_INTERVAL = 0.4
_inflight: dict[str, list[Any]] = {}
_inflight_lock = Lock()
_miss_lock = Lock()
_admit = BoundedSemaphore(_GATE_SIZE)
_BUSY = "Server busy. Retry in a minute."
_ERROR = "__nso_mn_error__"
_log = logging.getLogger(__name__)
_T = TypeVar("_T")


class _ResultCache:
    def __init__(self, max_bytes: int = 16 << 20, ttl: int = 900) -> None:
        self.max_bytes = max_bytes
        self.ttl = ttl
        self._lock = Lock()
        self._items: OrderedDict[str, tuple[float, str, int]] = OrderedDict()
        self._bytes = 0

    def get(self, key: str) -> Any:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expiry, text, size = item
            if expiry <= time.monotonic():
                del self._items[key]
                self._bytes -= size
                return None
            self._items.move_to_end(key)
        return json.loads(text)

    def put(self, key: str, result: Any, ttl: int | None = None) -> None:
        text = json.dumps(result, ensure_ascii=False)
        size = len(key.encode()) + len(text.encode())
        if size > self.max_bytes:
            return
        with self._lock:
            previous = self._items.pop(key, None)
            if previous:
                self._bytes -= previous[2]
            while self._bytes + size > self.max_bytes:
                self._bytes -= self._items.popitem(last=False)[1][2]
            self._items[key] = time.monotonic() + (self.ttl if ttl is None else ttl), text, size
            self._bytes += size


_results: _ResultCache | None = None
_daily_limit = 5000
_day = -1
_misses = 0


def _enable_hosted() -> None:
    global _clients, _results, _daily_limit, _misses
    _daily_limit = int(os.getenv("NSO_MN_DAILY_MISSES", "5000"))
    _misses = 0
    _results = _ResultCache()
    agent = f"nso-mn/{__version__} hosted-mcp (+https://github.com/Lhamsuren/nso-mn)"
    _clients = {
        lang: Client(lang, timeout=10, max_attempts=2, cache_max_bytes=32 << 20, user_agent=agent)
        for lang in ("mn", "en")
    }
    # 1212.mn publishes maxCalls 1000 per 100 s (10/s per IP). Two clients at
    # 0.4 s stay at or under 5/s, half of that, while calls overlap in flight.
    # A long Retry-After fails fast (not cached) instead of filling the gate.
    for client in _clients.values():
        client._interval = _HOSTED_INTERVAL
        client._max_wait = _LOCK_TIMEOUT


def _charge_miss() -> None:
    # Unix days roll over at midnight UTC.
    global _day, _misses
    with _miss_lock:
        today = int(time.time()) // 86400
        if today != _day:
            _day, _misses = today, 0
        if _misses >= _daily_limit:
            raise ToolError("Daily limit reached for the hosted server. "
                            "Install nso-mn locally (pip install 'nso-mn[mcp]') or retry tomorrow.")
        _misses += 1


def _message(exc: NSOError) -> str:
    """Actionable tool error text for an SDK error."""
    if isinstance(exc, SelectionError):
        return f"{str(exc)[:400]} Check codes with describe_table."
    if isinstance(exc, QueryTooLargeError):
        return str(exc)
    if isinstance(exc, NotFoundError):
        return "Table not found. Use search_tables in the same language."
    return f"{str(exc)[:300]} Check the query or retry later."


@contextmanager
def _client(lang: Lang) -> Iterator[Client]:
    """Admit a call and expose actionable SDK errors.

    Over stdio calls are serialized and wait for the lock as before. The hosted
    server bounds concurrent calls with the gate instead; each client still spaces
    its upstream requests, and _single_flight merges identical concurrent queries.
    """
    hosted = _results is not None
    if hosted and not _admit.acquire(blocking=False):
        raise ToolError(_BUSY)
    try:
        if not hosted:
            _lock.acquire()
        try:
            yield _clients[lang]
        except NSOError as exc:
            raise ToolError(_message(exc)) from exc
        finally:
            if not hosted:
                _lock.release()
    finally:
        if hosted:
            _admit.release()


@contextmanager
def _single_flight(key: str) -> Iterator[None]:
    """Let one hosted call per cache key reach upstream; duplicates wait, then hit the cache."""
    with _inflight_lock:
        entry = _inflight.setdefault(key, [Lock(), 0])
        entry[1] += 1
    try:
        if not entry[0].acquire(timeout=_LOCK_TIMEOUT):
            raise ToolError(_BUSY)
        try:
            yield
        finally:
            entry[0].release()
    finally:
        with _inflight_lock:
            entry[1] -= 1
            if not entry[1]:
                del _inflight[key]


def _call(tool: str, lang: Lang, key_args: dict[str, Any], fn: Callable[[Client], _T]) -> _T:
    cache = _results
    start = time.monotonic()
    hit = ok = False
    try:
        for name, maximum in (("query", 200), ("path", 300), ("filter", 100)):
            if len(key_args.get(name) or "") > maximum:
                raise ToolError(f"{name} must be at most {maximum} characters.")
        if key_args["limit"] < 1 or key_args.get("offset", 0) < 0:
            raise ToolError("Use a positive limit and a nonnegative offset.")
        if cache is None:
            with _client(lang) as client:
                return fn(client)

        # Key order is fixed per tool and selection order can matter (a variable
        # named by code and by text: the later entry wins), so never sort keys.
        key = json.dumps([tool, lang, *key_args.values()], ensure_ascii=False)
        result = cache.get(key)
        if result is None:
            with _client(lang) as client, _single_flight(key):
                result = cache.get(key)
                if result is None:
                    _charge_miss()
                    try:
                        result = fn(client)
                    except (NotFoundError, SelectionError, QueryTooLargeError) as exc:
                        # Deterministic caller errors: remember them briefly so a
                        # repeated bad query cannot drain the shared daily cap.
                        cache.put(key, {_ERROR: _message(exc)}, ttl=300)
                        raise
                    cache.put(key, result)
                else:
                    hit = True
        else:
            hit = True
        if isinstance(result, dict) and _ERROR in result:
            raise ToolError(result[_ERROR])
        ok = True
        return result
    finally:
        if cache is not None:
            _log.info("tool=%s lang=%s cache=%s ms=%d ok=%s", tool, lang,
                      "hit" if hit else "miss", int((time.monotonic() - start) * 1000), ok)


@server.tool(annotations=_hints)
def search_tables(query: str, lang: Lang = "mn", limit: int = 10) -> list[dict[str, Any]]:
    """Search Mongolian (mn) or English (en) tables by whole words only.
    Mongolian titles are UPPERCASE Cyrillic. Matching is case-insensitive.
    If empty, try a shorter or different word or the other language. Maximum 20 hits.
    """
    limit = min(limit, 20)

    def run(client: Client) -> list[dict[str, Any]]:
        return [dict(path=h.path, title=h.title, published=h.published, score=h.score)
                for h in client.search(query)[:limit]]

    args = dict(query=query, limit=limit)
    return _call("search_tables", lang, args, run)


@server.tool(annotations=_hints)
def describe_table(path: str, lang: Lang = "mn", variable: str | None = None,
                   filter: str | None = None, limit: int = 30, offset: int = 0) -> dict[str, Any]:
    """Inspect Mongolian (mn) or English (en) variables and codes after whole-word search.
    Specify a variable by code or name to filter its labels or codes by substring.
    Use offset to page through categories.
    """
    limit = min(limit, 500)

    def run(client: Client) -> dict[str, Any]:
        table = client.table(path)
        axis, newest = _time_axis(table)
        variables = []
        for var in [table.variable(variable)] if variable else table.variables:
            labels = dict(zip(var.values, var.value_texts))
            term = filter.casefold() if variable and filter else ""
            values = [dict(code=c, label=v) for c, v in labels.items()
                      if term in v.casefold() or term in c.casefold()]
            item = dict(code=var.code, text=var.text, is_time=var.code == axis,
                        count=len(var.values), values=values[offset:offset + limit])
            if var.code == axis and newest:
                item["time_range"] = [labels[newest[-1]], labels[newest[0]]]
            variables.append(item)
        return dict(title=table.title, notes="\n".join(table.notes)[:500], variables=variables)

    args = dict(path=path, variable=variable, filter=filter, limit=limit, offset=offset)
    return _call("describe_table", lang, args, run)


@server.tool(annotations=_hints)
def get_data(path: str, selection: dict[str, list[str] | Literal["*"]] | None = None,
             lang: Lang = "mn", last: int | None = None, limit: int = 200,
             offset: int = 0) -> dict[str, Any]:
    """Read Mongolian (mn) or English (en) data after whole-word search.
    Prefer category codes from describe_table. Use lists or "*" and last for recent periods.
    Request at most 5000 cells. Follow next_offset with the same query for more rows.
    Null means missing, never zero. Always cite source.
    """
    limit = min(limit, 500)

    def run(client: Client) -> dict[str, Any]:
        estimate = client.estimate(path, selection, last=last)
        if estimate.cells > 5000:
            raise QueryTooLargeError(
                f"{estimate.cells} cells exceed 5000. Narrow the selection or use last.")
        data = client.get(path, selection, last=last, max_cells=5000, max_requests=1)
        columns = data._columns()
        rows = [[row[c] for c in columns] for row in data.rows[offset:offset + limit]]
        result = dict(path=data.table_path, title=data.title, updated=data.updated,
                      source=data.source, source_url=data.source_url, columns=columns,
                      rows=rows, total_rows=len(data), offset=offset,
                      cells_requested=estimate.cells, notes=data.notes)
        while True:
            end = offset + len(rows)
            result["next_offset"] = end if end < len(data) else None
            # The SDK emits both structured content and its escaped JSON text.
            text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            size = len(text.encode()) + len(json.dumps(text, ensure_ascii=False).encode())
            if size + 256 <= 32 * 1024:
                return result
            if len(rows) <= 1:
                raise ToolError("A row or table metadata exceeds 32 KiB. Use the Python client.")
            del rows[(len(rows) + 1) // 2:]

    args = dict(path=path, selection=selection, last=last, limit=limit, offset=offset)
    return _call("get_data", lang, args, run)


def _forbid_unknown_arguments() -> None:
    """Reject misspelled arguments (e.g. "selections") instead of silently dropping them."""
    for tool in server._tool_manager.list_tools():
        base = tool.fn_metadata.arg_model
        tool.fn_metadata.arg_model = type(base.__name__, (base,), {
            "__module__": base.__module__,
            "model_config": {**base.model_config, "extra": "forbid"},
        })
        tool.parameters["additionalProperties"] = False


_forbid_unknown_arguments()


@server.custom_route("/healthz", methods=["GET"])
async def health(request: Any) -> Any:
    from starlette.responses import JSONResponse

    return JSONResponse({"status": "ok", "version": __version__})


def main(argv: list[str] | None = None) -> None:
    """Run over stdio by default, or serve stateless HTTP."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--allowed-host", action="append", default=[])
    args = parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr)
    if not args.http:
        server.run(transport="stdio")
        return

    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    _enable_hosted()
    logging.basicConfig(stream=sys.stderr, force=True)
    _log.setLevel(logging.INFO)
    # SDK diagnostics can include untrusted request headers and tool arguments.
    logging.getLogger("mcp").setLevel(logging.CRITICAL)
    app = server.streamable_http_app(
        stateless_http=True, json_response=True, max_request_body_size=64 * 1024,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[*args.allowed_host, "127.0.0.1:*", "localhost:*"],
            allowed_origins=["https://claude.ai", "https://chatgpt.com"],
        ),
    )
    uvicorn.run(app, host=args.host, port=args.port, access_log=False, proxy_headers=False,
                server_header=False, limit_concurrency=32, timeout_keep_alive=5)


if __name__ == "__main__":
    main()
