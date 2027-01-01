"""Read-only stdio tools for Mongolia's NSO catalogue."""

import json
import logging
import sys
from contextlib import contextmanager
from threading import Lock
from typing import Any, Iterator, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from .client import Client, _time_axis
from .errors import NotFoundError, NSOError, QueryTooLargeError, SelectionError

Lang = Literal["mn", "en"]
server = MCPServer("nso-mn")
_hints = ToolAnnotations(readOnlyHint=True, idempotentHint=True)
_clients = {"mn": Client(), "en": Client("en")}
_lock = Lock()


@contextmanager
def _client(lang: Lang) -> Iterator[Client]:
    """Serialize access across both languages and expose actionable SDK errors."""
    with _lock:
        try:
            yield _clients[lang]
        except SelectionError as exc:
            raise ToolError(f"{str(exc)[:400]} Check codes with describe_table.") from exc
        except QueryTooLargeError as exc:
            raise ToolError(str(exc)) from exc
        except NotFoundError as exc:
            raise ToolError("Table not found. Use search_tables in the same language.") from exc
        except NSOError as exc:
            raise ToolError(f"{str(exc)[:300]} Check the query or retry later.") from exc


def _limit(limit: int, offset: int, maximum: int) -> int:
    if limit < 1 or offset < 0:
        raise ToolError("Use a positive limit and a nonnegative offset.")
    return min(limit, maximum)


@server.tool(annotations=_hints)
def search_tables(query: str, lang: Lang = "mn", limit: int = 10) -> list[dict[str, Any]]:
    """Search Mongolian (mn) or English (en) tables by whole words only.
    Mongolian titles are UPPERCASE Cyrillic. Matching is case-insensitive.
    If empty, try a shorter or different word or the other language. Maximum 20 hits.
    """
    limit = _limit(limit, 0, 20)
    with _client(lang) as client:
        return [dict(path=h.path, title=h.title, published=h.published, score=h.score)
                for h in client.search(query)[:limit]]


@server.tool(annotations=_hints)
def describe_table(path: str, lang: Lang = "mn", variable: str | None = None,
                   filter: str | None = None, limit: int = 30, offset: int = 0) -> dict[str, Any]:
    """Inspect Mongolian (mn) or English (en) variables and codes after whole-word search.
    Specify a variable by code or name to filter its labels or codes by substring.
    Use offset to page through categories.
    """
    limit = _limit(limit, offset, 500)
    with _client(lang) as client:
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


@server.tool(annotations=_hints)
def get_data(path: str, selection: dict[str, list[str] | Literal["*"]] | None = None,
             lang: Lang = "mn", last: int | None = None, limit: int = 200,
             offset: int = 0) -> dict[str, Any]:
    """Read Mongolian (mn) or English (en) data after whole-word search.
    Prefer category codes from describe_table. Use lists or "*" and last for recent periods.
    Request at most 5000 cells. Follow next_offset with the same query for more rows.
    Null means missing, never zero. Always cite source.
    """
    limit = _limit(limit, offset, 500)
    with _client(lang) as client:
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


def main() -> None:
    """Run the optional MCP server over stdio."""
    logging.basicConfig(stream=sys.stderr)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
