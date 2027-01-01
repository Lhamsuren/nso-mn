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
from .errors import NotFoundError, NSOError, SelectionError
from .models import Dataset, Node, Row, SearchHit, Table, Variable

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
                return max(fallback, seconds)
            except (ValueError, TypeError, OverflowError):
                break
    return fallback


def _period(value: str) -> date:
    match = re.fullmatch(r"(\d{4})(?:-(?:Q([1-4])|(\d{2})(?:-(\d{2}))?))?", value)
    if not match:
        raise ValueError(value)
    year, quarter, month, day = match.groups()
    return date(int(year), 3 * int(quarter) if quarter else int(month or 1), int(day or 1))


def _time_axis(table: Table) -> tuple[str | None, list[str]]:
    marked = [v for v in table.variables if v.time]
    for var in marked or table.variables:
        for values in (var.value_texts, var.values):
            try:
                dates = [_period(v) for v in values]
            except ValueError:
                continue
            if dates:
                periods = dict(zip(var.values, dates))
                return var.code, sorted(var.values, key=periods.__getitem__, reverse=True)
    if marked:
        # PxWeb commonly lists opaque time labels newest first.
        return marked[0].code, marked[0].values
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


def _chunks(query: Query, axis: str | None, limit: int) -> Iterator[Query]:
    count = prod(map(len, query.values()))
    if count <= limit:
        yield query
        return
    candidates = [k for k, values in query.items() if k != axis and len(values) > 1]
    key = max(candidates or list(query), key=lambda k: len(query[k]))
    values = query[key]
    width = max(1, limit // (count // len(values)))
    for start in range(0, len(values), width):
        yield from _chunks({**query, key: values[start:start + width]}, axis, limit)


class Client:
    """A reusable, rate-limited client for a single language and database."""

    def __init__(
        self, lang: str = "mn", *, base_url: str = "https://data.1212.mn/api/v1",
        database: str = "NSO", min_interval: float = 1.1, timeout: float = 30.0,
        max_attempts: int = 3, user_agent: str = _AGENT, transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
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

    def _request(self, path: str = "", *, search: str | None = None,
                 query: Query | None = None, decimal: bool = False) -> Any:
        url = self._base + "".join("/" + quote(p, safe="") for p in path.split("/") if p)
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
        for attempt in range(self._attempts):
            with self._lock:
                wait = self._next - self._clock()
                if wait > 0:
                    self._sleep(wait)
                self._next = self._clock() + self._interval
                try:
                    status, response_headers, raw = self._transport.request(
                        method, url, body, headers, self._timeout
                    )
                except (OSError, HTTPException) as exc:
                    if attempt + 1 == self._attempts:
                        raise NSOError(f"Network error: {exc}") from exc
                    self._next = max(self._next, self._clock() + 2 ** attempt)
                    continue
                if status == 429 or 500 <= status < 600:
                    delay = _delay(response_headers, 2 ** attempt)
                    self._next = max(self._next, self._clock() + delay)
                    if attempt + 1 < self._attempts:
                        continue
            if not 200 <= status < 300:
                error = NotFoundError if status in (400, 404) else NSOError
                raise error(f"HTTP {status} for {url}", status)
            if len(raw) > _MAX_BYTES:
                raise NSOError("Response exceeds 50 MiB")
            try:
                return json.loads(raw.decode("utf-8-sig"), parse_float=Decimal if decimal else float)
            except ValueError as exc:
                raise NSOError(f"Invalid JSON from {url}") from exc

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
        variables = [
            Variable(v["code"], v["text"], v["values"], v.get("valueTexts", v["values"]),
                     v.get("elimination", False), v.get("time", False))
            for v in data["variables"]
        ]
        return Table(name, data["title"], variables)

    def get(self, path: Path, selection: Selection | None = None, *,
            last: int | None = None, max_cells: int = 100_000,
            decimal: bool = False) -> Dataset:
        """Download labelled rows, optionally limiting periods and POST size."""
        if type(max_cells) is not int or max_cells < 1:
            raise SelectionError("max_cells must be a positive integer")
        table = self.table(path)
        query, axis = _select(table, selection, last)
        single = prod(map(len, query.values())) <= max_cells
        result: Dataset | None = None
        indexed: list[tuple[tuple[str, ...], Row]] = []
        for part in _chunks(query, axis, max_cells):
            data = self._request(table.path, query=part, decimal=decimal)
            chunk, keys = jsonstat.parse(data, table.path, decimal, limit=max_cells)
            if result is None:
                result = chunk
                result.title = result.title or table.title
            elif chunk.dimensions != result.dimensions:
                raise NSOError("Dimensions changed between chunks")
            if single:
                return chunk
            if {d.code for d in chunk.dimensions} != set(part):
                raise NSOError("Unexpected dimensions in chunk")
            for i, dim in enumerate(chunk.dimensions):
                if {key[i] for key in keys} != set(part[dim.code]):
                    raise NSOError(f"Unexpected categories in chunk for {dim.text}")
            indexed.extend(zip(keys, chunk.rows))

        assert result is not None
        # Inner-axis splits interleave rows. Sort by codes, since labels can repeat.
        ranks = [{c: i for i, c in enumerate(query[d.code])} for d in result.dimensions]
        indexed.sort(key=lambda pair: tuple(r[c] for r, c in zip(ranks, pair[0])))
        result.rows = [row for _, row in indexed]
        return result
