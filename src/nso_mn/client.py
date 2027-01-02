"""Throttled PxWeb v1 requests and selection planning."""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import date
from decimal import Decimal
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from math import prod
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence, Union
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import __version__, jsonstat
from .errors import NotFoundError, NSOError, QueryError, QueryTooLargeError, SelectionError
from .models import Dataset, Estimate, Node, Row, SearchHit, Table, Variable

Path = Union[str, Sequence[str]]
Selection = Mapping[str, Union[str, Sequence[str]]]
Query = dict[str, list[str]]
Response = tuple[int, Mapping[str, str], bytes]
_MAX_BYTES = 50 * 1024 * 1024
_AGENT = f"nso-mn/{__version__} (+https://github.com/Lhamsuren/nso-mn)"


class Transport(Protocol):
    """Injectable HTTP interface. Raise OSError for network failures."""

    def request(self, method: str, url: str, body: bytes | None,
                headers: Mapping[str, str], timeout: float) -> Response:
        """Return status, headers and raw response bytes."""
        ...


class _Redirects(HTTPRedirectHandler):
    def redirect_request(self, req: Request, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> Request | None:
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            raise NSOError("Refusing cross-origin redirect", code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Urllib:
    def request(self, method: str, url: str, body: bytes | None,
                headers: Mapping[str, str], timeout: float) -> Response:
        req = Request(url, data=body, headers=dict(headers), method=method)
        try:
            response = build_opener(_Redirects()).open(req, timeout=timeout)
        except HTTPError as exc:
            with exc:
                return exc.code, dict(exc.headers), b""
        with response:
            return response.status, dict(response.headers), response.read(_MAX_BYTES + 1)


def _path(path: Path) -> str:
    parts = path.split("/") if isinstance(path, str) else path
    return "/".join(p for p in parts if p)


def _delay(headers: Mapping[str, str], fallback: float) -> float:
    for key, value in headers.items():
        if key.lower() == "retry-after":
            try:
                seconds = float(value) if value.isdigit() else (
                    parsedate_to_datetime(value).timestamp() - time.time()
                )
                return min(60, max(fallback, seconds))
            except (ValueError, TypeError, OverflowError):
                break
    return min(60, fallback)


def _period(value: str) -> date:
    match = re.fullmatch(r"(\d{4})(?:[- ]?Q *([1-4])|M(\d{2})|-(\d{2})(?:-(\d{2}))?)?", value)
    if not match:
        raise ValueError(value)
    year, quarter, m, month, day = match.groups()
    return date(int(year), 3 * int(quarter) - 2 if quarter else int(m or month or 1), int(day or 1))


def _time_axis(table: Table) -> tuple[str | None, list[str]]:
    marked = [v for v in table.variables if v.time]
    temporal = r"он|сар|улирал|жил|хугацаа|year|month|quarter|period|time"
    for var in marked or table.variables:
        if not var.time and not re.search(temporal, f"{var.code} {var.text}", re.I):
            continue
        try:
            dates = [_period(label) for label in var.value_texts]
        except ValueError:
            if var.time:
                return var.code, var.values
            continue
        if dates and len(dates) == len(var.values):
            periods = dict(zip(var.values, dates))
            return var.code, sorted(var.values, key=periods.__getitem__, reverse=True)
    return None, []


def _select(table: Table, selection: Selection | None, last: int | None) -> tuple[Query, str | None]:
    query = {v.code: v.values for v in table.variables}
    for key, choice in (selection or {}).items():
        var = table.variable(key)
        if choice == "*":
            continue
        items = [choice] if isinstance(choice, str) else choice
        selected = {var.code_for(item) for item in items}
        if not selected:
            raise SelectionError(f"Empty selection for {var.text}")
        query[var.code] = [code for code in var.values if code in selected]
    axis, newest = _time_axis(table)
    if last is not None:
        if type(last) is not int or last < 1:
            raise SelectionError("last must be a positive integer")
        if axis is None:
            raise SelectionError("No time variable for last")
        allowed = set(query[axis])
        recent = set([code for code in newest if code in allowed][:last])
        query[axis] = [code for code in query[axis] if code in recent]
    return query, axis


def _split(query: Query, axis: str | None, limit: int) -> tuple[str, int] | None:
    count = prod(map(len, query.values()))
    if count <= limit:
        return None
    candidates = [k for k, values in query.items() if k != axis and len(values) > 1]
    key = max(candidates or list(query), key=lambda k: len(query[k]))
    values = query[key]
    width = max(1, limit // (count // len(values)))
    return key, width


def _requests(query: Query, axis: str | None, limit: int) -> int:
    # Every split with width > 1 fits immediately. Singleton slices share a plan.
    split = _split(query, axis, limit)
    if split is None:
        return 1
    key, width = split
    size = len(query[key])
    if width > 1:
        return (size + width - 1) // width
    return size * _requests({**query, key: query[key][:1]}, axis, limit)


def _chunks(query: Query, axis: str | None, limit: int) -> Iterator[Query]:
    split = _split(query, axis, limit)
    if split is None:
        yield query
        return
    key, width = split
    values = query[key]
    for start in range(0, len(values), width):
        yield from _chunks({**query, key: values[start:start + width]}, axis, limit)


class Client:
    """A reusable, rate-limited client for a single language and database."""

    def __init__(
        self, lang: str = "mn", *, base_url: str = "https://data.1212.mn/api/v1",
        database: str = "NSO", min_interval: float = 1.1, timeout: float = 30.0,
        max_attempts: int = 3, user_agent: str = _AGENT, transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic, cache: bool = True,
        cache_max_bytes: int | None = None,
    ) -> None:
        if lang not in ("mn", "en"):
            raise ValueError("lang must be mn or en")
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self._base = f"{base_url.rstrip('/')}/{lang}/{quote(database, safe='')}"
        self._interval = max(1.0, min_interval)
        self._timeout = timeout
        self._attempts = max_attempts
        self._agent = user_agent
        self._transport = transport if transport is not None else _Urllib()
        self._sleep = sleep
        self._clock = monotonic
        self._lock = threading.Lock()
        self._next = float("-inf")
        self._hold = float("-inf")  # no request may start before this (backoff)
        self._max_wait: float | None = None  # hosted servers fail fast instead of queuing

        self._cache: dict[tuple[str, bytes | None], tuple[float, bytes]] = {}
        self._enabled = cache
        self._cache_max_bytes = cache_max_bytes
        self._cache_bytes = 0

    def clear_cache(self) -> None:
        """Discard cached responses without resetting the throttle."""
        with self._lock:
            self._cache.clear()
            self._cache_bytes = 0

    def _store(self, key: tuple[str, bytes | None], raw: bytes, ttl: int) -> None:
        limit = self._cache_max_bytes
        if limit is not None and len(raw) > limit // 4:
            return
        with self._lock:
            now = self._clock()
            stale = [k for k, (expiry, _) in self._cache.items() if expiry <= now or k == key]
            for old in stale:
                self._cache_bytes -= len(self._cache.pop(old)[1])
            while limit is not None and self._cache_bytes + len(raw) > limit:
                oldest = next(iter(self._cache))
                self._cache_bytes -= len(self._cache.pop(oldest)[1])
            self._cache[key] = now + ttl, raw
            self._cache_bytes += len(raw)

    def _back_off(self, delay: float) -> None:
        with self._lock:
            self._hold = max(self._hold, self._clock() + delay)
            self._next = max(self._next, self._hold)

    def _url(self, path: str) -> str:
        return self._base + "".join("/" + quote(p, safe="") for p in path.split("/") if p)

    def _request(self, path: str = "", *, search: str | None = None,
                 query: Query | None = None, decimal: bool = False) -> Any:
        url = self._url(path)
        if search is not None:
            url += "?" + urlencode({"query": search})
        headers = {"User-Agent": self._agent, "Accept": "application/json"}
        body = None
        if query is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps({
                "query": [{"code": code, "selection": {"filter": "item", "values": values}}
                          for code, values in query.items()],
                "response": {"format": "json-stat2"},
            }).encode()
        method = "POST" if body else "GET"
        key = (url, body)
        parser = Decimal if decimal else float
        if self._enabled:
            with self._lock:
                cached = self._cache.get(key)
            if cached and self._clock() < cached[0]:
                return json.loads(cached[1].decode("utf-8-sig"), parse_float=parser)
        for attempt in range(self._attempts):
            # Reserve a start slot under the lock, then wait and send outside it,
            # so concurrent callers stay spaced by the interval but overlap in flight.
            # A backoff that arrives while waiting moves _hold past the slot: re-reserve.
            while True:
                with self._lock:
                    start = max(self._clock(), self._next, self._hold)
                    if self._max_wait is not None and start - self._clock() > self._max_wait:
                        raise NSOError("1212.mn is rate limiting requests. Retry later.")
                    self._next = start + self._interval
                wait = start - self._clock()
                if wait > 0:
                    self._sleep(wait)
                with self._lock:
                    if start >= self._hold:
                        break
            try:
                status, response_headers, raw = self._transport.request(
                    method, url, body, headers, self._timeout
                )
            except (OSError, HTTPException) as exc:
                if attempt + 1 == self._attempts:
                    raise NSOError(f"Network error: {exc}") from exc
                self._back_off(min(60, 2 ** attempt))
                continue
            if status == 429 or 500 <= status < 600:
                self._back_off(_delay(response_headers, 2 ** attempt))
                if attempt + 1 < self._attempts:
                    continue
            if not 200 <= status < 300:
                if status == 400 and body:
                    raise QueryError("HTTP 400: selection rejected. Check category codes.", status)
                error = NotFoundError if status in (400, 404) else NSOError
                raise error(f"HTTP {status} for {url}", status)
            if len(raw) > _MAX_BYTES:
                raise NSOError("Response exceeds 50 MiB")
            try:
                data = json.loads(raw.decode("utf-8-sig"), parse_float=parser)
            except ValueError as exc:
                raise NSOError(f"Invalid JSON from {url}") from exc

            if self._enabled:
                ttl = 900 if body else 3600 if isinstance(data, dict) else 86400
                self._store(key, raw, ttl)
            return data

    def list(self, path: Path = "") -> list[Node]:
        """List immediate children of a folder."""
        folder = _path(path)
        return [Node(n["id"], n["type"], n["text"], _path([folder, n["id"]]), n.get("updated"))
                for n in self._request(folder)]

    def walk(self, path: Path = "") -> Iterator[Node]:
        """Yield descendant tables lazily in depth-first order."""
        for node in self.list(path):
            if node.is_table:
                yield node
            else:
                yield from self.walk(node.path)

    def search(self, query: str) -> list[SearchHit]:
        """Search for whole words in the selected language."""
        hits = []
        for hit in self._request(search=query):
            folder = _path(hit["path"])
            hits.append(SearchHit(hit["id"], folder, hit["title"], hit["score"],
                                  hit.get("published"), _path([folder, hit["id"]])))
        return hits

    def table(self, path: Path) -> Table:
        """Fetch a table's title and available categories."""
        name = _path(path)
        data = self._request(name)
        if not isinstance(data, dict) or "variables" not in data:
            raise NotFoundError("Expected a table path. Check the catalogue for the table ID.")
        variables = [
            Variable(v["code"], v["text"], v["values"], v.get("valueTexts", v["values"]),
                     v.get("elimination", False), v.get("time", False))
            for v in data["variables"]
        ]
        return Table(name, data["title"], variables, jsonstat.notes(data))

    def _plan(self, path: Path, selection: Selection | None, last: int | None,
              max_cells: int) -> tuple[Table, Query, str | None, int, int]:
        if type(max_cells) is not int or max_cells < 1:
            raise SelectionError("max_cells must be a positive integer")
        table = self.table(path)
        query, axis = _select(table, selection, last)
        return table, query, axis, prod(map(len, query.values())), _requests(query, axis, max_cells)

    def estimate(self, path: Path, selection: Selection | None = None, *,
                 last: int | None = None, max_cells: int = 100_000) -> Estimate:
        """Preview the labelled selection and POST budget using metadata only."""
        table, query, _, cells, requests = self._plan(path, selection, last, max_cells)
        labels = {}
        for var in table.variables:
            lookup = dict(zip(var.values, var.value_texts))
            labels[var.text] = [lookup[c] for c in query[var.code]]
        return Estimate(cells, requests, labels)

    def get(self, path: Path, selection: Selection | None = None, *,
            last: int | None = None, max_cells: int = 100_000,
            decimal: bool = False, codes: bool = False, max_requests: int = 50) -> Dataset:
        """Download labelled rows after checking the planned POST budget."""
        if type(max_requests) is not int or max_requests < 1:
            raise SelectionError("max_requests must be a positive integer")
        table, query, axis, cells, requests = self._plan(path, selection, last, max_cells)
        if requests > max_requests:
            raise QueryTooLargeError(
                f"{cells} cells require {requests} POSTs (max_requests={max_requests}). "
                "Narrow the selection or use last.")
        result: Dataset | None = None
        indexed: list[tuple[tuple[str, ...], Row]] = []
        for part in _chunks(query, axis, max_cells):
            data = self._request(table.path, query=part, decimal=decimal)
            chunk, keys = jsonstat.parse(data, table.path, decimal, codes=codes, limit=max_cells)
            if result is None:
                result = chunk
                result.source_url = self._url(table.path)
                result._time_column = next((d.text for d in result.dimensions if d.code == axis), None)
                result.title = result.title or table.title
            elif chunk.dimensions != result.dimensions:
                raise NSOError("Dimensions changed between chunks")
            if {d.code for d in chunk.dimensions} != set(part):
                raise NSOError("Unexpected dimensions in chunk")
            for i, dim in enumerate(chunk.dimensions):
                if {key[i] for key in keys} != set(part[dim.code]):
                    raise NSOError(f"Unexpected categories in chunk for {dim.text}")
            if requests == 1:
                return chunk
            indexed.extend(zip(keys, chunk.rows))

        assert result is not None
        # Inner-axis splits interleave rows. Sort by codes, since labels can repeat.
        ranks = [{c: i for i, c in enumerate(query[d.code])} for d in result.dimensions]
        indexed.sort(key=lambda pair: tuple(r[c] for r, c in zip(ranks, pair[0])))
        result.rows = [row for _, row in indexed]
        if any("status" in row for row in result):
            for row in result:
                row.setdefault("status", None)
        return result
