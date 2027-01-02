"""Offline MCP SDK and direct tool tests."""

import asyncio
import json

import pytest

from test_client import CPI, Fake, fixture

pytest.importorskip("mcp")
from mcp.client import Client
from mcp.server.mcpserver.exceptions import ToolError

from nso_mn import mcp_server as api

CHOICE = {"Суурь он": ["0"], "Бүлэг": ["0", "1"]}


def test_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake("meta_cpi", "data_cpi_jsonstat2", "search_index", (404, {}, b""))
    monkeypatch.setitem(api._clients, "mn", fake.client)
    info = api.describe_table(CPI, variable="Сар", filter="2026-10")
    axis = info["variables"][0]
    assert axis["time_range"][1] == "2026-11" and len(axis["values"]) == 1
    with pytest.raises(ToolError, match="10542.*last"):
        api.get_data(CPI)
    assert len(fake.calls) == 1
    first = api.get_data(CPI, CHOICE, last=3, limit=2)
    rest = api.get_data(CPI, CHOICE, last=3, offset=first["next_offset"])
    assert len(rest["rows"]) == 4 and rest["next_offset"] is None
    assert len(fake.calls) == 2
    assert len(api.search_tables("индекс", limit=1)) == 1
    assert len(api.search_tables("индекс", limit=50)) == min(20, len(fixture("search_index")))
    with pytest.raises(ToolError, match="search_tables"):
        api.describe_table("missing")

    async def session() -> None:
        async with Client(api.server) as client:
            tools = (await client.list_tools()).tools
            assert len(tools) == 3 and all(t.annotations.read_only_hint for t in tools)
            result = await client.call_tool("get_data", dict(path=CPI, selection=CHOICE, last=3))
            assert not result.is_error and result.structured_content["total_rows"] == 6
            error = await client.call_tool("get_data", dict(path=CPI, selection={"bad": "*"}))
            assert error.is_error and "describe_table" in error.content[0].text

    asyncio.run(session())


def test_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    body = fixture("data_cpi_jsonstat2")
    body["dimension"]["Бүлэг"]["category"]["label"] = {"0": "Ү" * 4000, "1": "Ү" * 4000}
    fake = Fake("meta_cpi", body)
    monkeypatch.setitem(api._clients, "mn", fake.client)
    page = api.get_data(CPI, CHOICE, last=3)
    assert len(json.dumps(page, ensure_ascii=False).encode()) <= 32768
    assert 0 < page["next_offset"] == len(page["rows"]) < 6

    async def wire() -> None:
        async with Client(api.server) as client:
            result = await client.call_tool("get_data", dict(path=CPI, selection=CHOICE, last=3))
            assert not result.is_error
            assert len(result.model_dump_json(by_alias=True).encode()) <= 32768

    asyncio.run(wire())


def test_page_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    codes = [str(i) for i in range(501)]
    meta = {"title": "Demo", "variables": [{"code": "g", "text": "g", "values": codes}]}
    body = {"id": ["g"], "size": [501], "value": [1] * 501,
            "dimension": {"g": {"category": {"index": codes}}}}
    fake = Fake(meta, body)
    monkeypatch.setitem(api._clients, "en", fake.client)
    page = api.get_data("demo", lang="en", limit=999)
    assert len(page["rows"]) == page["next_offset"] == 500
    assert api.get_data("demo", lang="en", offset=500)["rows"] == [["500", 1.0]]
    assert len(fake.calls) == 2


def test_busy(monkeypatch):
    monkeypatch.setattr(api, "_admit", api.BoundedSemaphore(1))
    monkeypatch.setattr(api, "_LOCK_TIMEOUT", 0)
    for resource in (api._admit, api._lock):
        with resource, pytest.raises(ToolError, match="Server busy"):
            api.search_tables("q")
    with api._client("mn"):
        pass


@pytest.mark.parametrize("tool,args", [
    (api.search_tables, {"query": "ү" * 201}),
    (api.describe_table, {"path": "x" * 301}),
    (api.get_data, {"path": "x" * 301}),
    (api.describe_table, {"path": CPI, "filter": "x" * 101}),
])
def test_input_caps(tool, args):
    with pytest.raises(ToolError, match="characters"):
        tool(**args)


def test_lru_bytes():
    cache = api._ResultCache(max_bytes=10)
    for key in "ab":
        cache.put(key, "Ү")  # one key byte, two quotes and two UTF-8 bytes
    assert cache.get("a") == "Ү"
    cache.put("c", "Ү")
    cache.put("large", "abcdef")
    assert cache.get("b") is cache.get("large") is None
    assert cache.get("a") == cache.get("c") == "Ү"


def test_hosted_cache_and_budget(monkeypatch):
    from types import SimpleNamespace

    for name in ("_clients", "_results", "_day", "_misses", "_daily_limit"):
        monkeypatch.setattr(api, name, getattr(api, name))
    monkeypatch.setenv("NSO_MN_DAILY_MISSES", "2")
    api._enable_hosted()
    now = 0
    monkeypatch.setattr(api, "time", SimpleNamespace(time=lambda: now, monotonic=lambda: now))
    fake = Fake("search_index", "search_index", "search_index", cache=False)
    api._clients["mn"] = fake.client
    original = api.search_tables("q", limit=99)
    original.clear()
    with api._lock:
        assert api.search_tables("q", limit=20)
    assert len(fake.calls) == 1
    now = 900
    assert api.search_tables("q", limit=20)
    assert len(fake.calls) == 2
    with pytest.raises(ToolError, match="Daily limit reached"):
        api.search_tables("another")
    assert api.search_tables("q", limit=20)
    now = 86400
    assert api.search_tables("another")
    assert len(fake.calls) == 3


def test_failures_are_not_cached(monkeypatch):
    monkeypatch.setattr(api, "_results", api._ResultCache())
    monkeypatch.setattr(api, "_day", -1)
    monkeypatch.setattr(api, "_misses", 0)
    fake = Fake((404, {}, b""), "search_index")
    monkeypatch.setitem(api._clients, "mn", fake.client)
    with pytest.raises(ToolError):
        api.search_tables("retry")
    assert api.search_tables("retry")
