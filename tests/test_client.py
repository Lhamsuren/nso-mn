"""Offline integration tests for the client and CLI."""

from __future__ import annotations

import io
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from nso_mn import Client, NSOError, NotFoundError, SelectionError, cli, jsonstat

CPI = "Economy, environment/Consumer Price Index/DT_NSO_0600_001V3.px"
FOLDER = CPI.rsplit("/", 1)[0]
SELECT = {"Суурь он": "2015=100", "Бүлэг": ["0", "Хүнсний бараа, ундаа, ус"], "Сар": "*"}


def fixture(name: str) -> Any:
    return json.loads((Path(__file__).parent / "fixtures" / (name + ".json")).read_text("utf-8-sig"))


class Fake:
    def __init__(self, *responses: Any, **options: Any) -> None:
        self.responses = iter(responses)
        self.calls: list[Any] = []
        self.now = 0.0
        self.client = Client(transport=self, monotonic=lambda: self.now, sleep=self.sleep, **options)

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def request(self, method: str, url: str, body: bytes | None, headers: Any,
                timeout: float) -> tuple[int, dict[str, str], bytes]:
        payload = json.loads(body) if body else None
        self.calls.append((self.now, method, url, payload))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, tuple):
            return response
        if isinstance(response, str):
            response = fixture(response)
        return 200, {}, json.dumps(response).encode("utf-8-sig")


def test_navigation() -> None:
    fake = Fake("nav_root", "nav_economy", "nav_cpi_folder")
    assert any(n.path == "Economy, environment" for n in fake.client.list())
    assert any(n.path == FOLDER for n in fake.client.list(["Economy, environment"]))
    tables = fake.client.walk(FOLDER)
    assert len(fake.calls) == 2
    node = next(tables)
    assert node.is_table and node.updated == "2026-12-22T17:03:34"
    assert node.path == FOLDER + "/" + node.id
    assert fake.calls[-1][2].endswith("/mn/NSO/Economy%2C%20environment/Consumer%20Price%20Index")


def test_search() -> None:
    fake = Fake("search_index", "search_empty")
    hit = fake.client.search("индекс")[0]
    assert hit.path == "Regional development/Human development/DT_NSO_2700_005V1.px"
    assert parse_qs(urlsplit(fake.calls[0][2]).query) == {"query": ["индекс"]}
    assert fake.client.search("xyz") == []


def test_metadata() -> None:
    table = Fake("meta_cpi").client.table(CPI)
    assert [len(v.values) for v in table.variables] == [3, 14, 251]
    assert table.variable("Сар").code_for("2026-10") == "1"
    with pytest.raises(SelectionError, match="Бүлэг.*Ерөнхий индекс"):
        table.variable("Бүлэг").code_for("Ерөнхий индек")
    # A word stem, as an AI client would type it, suggests the full label and its code.
    with pytest.raises(SelectionError, match=r"Хүнсний бараа, ундаа, ус' \(code 1\)"):
        table.variable("Бүлэг").code_for("хүнс")


def test_cpi(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake("meta_cpi", "data_cpi_jsonstat2")
    ds = fake.client.get(CPI, SELECT, last=3)
    _, method, url, payload = fake.calls[1]
    assert method == "POST" and url == fake.calls[0][2]
    assert payload["response"] == {"format": "json-stat2"}
    assert [q["selection"]["values"] for q in payload["query"]] == [
        ["0"], ["0", "1"], ["0", "1", "2"]]
    assert len(ds) == 6 and ds.updated == "2026-12-08T00:00:00Z"
    assert ds.rows[4] == {"Суурь он": "2015=100", "Бүлэг": "Хүнсний бараа, ундаа, ус",
                          "Сар": "2026-10", "value": None, "status": ".."}
    assert all(row["value"] is None for row in ds)
    assert ds.to_records() == ds.rows
    raw = io.BytesIO()
    output = io.TextIOWrapper(raw, encoding="utf-8", newline="")
    ds.to_csv(output)
    output.flush()
    assert raw.getvalue().startswith("\ufeffСуурь он,Бүлэг,Сар,value,status\n".encode())
    monkeypatch.setitem(sys.modules, "pandas", None)
    with pytest.raises(ImportError, match="nso-mn"):
        ds.to_pandas()


def cube(groups: list[str], values: list[float]) -> dict[str, Any]:
    return {"id": ["t", "g"], "size": [2, len(groups)], "value": values,
            "dimension": {"t": {"label": "Year", "category": {"index": {"2": 1, "1": 0}}},
                          "g": {"label": "Group", "category": {"index": groups}}}}


@pytest.mark.parametrize("decimal", [False, True])
def test_chunking(decimal: bool) -> None:
    meta = {"title": "Demo", "variables": [
        {"code": "t", "text": "Year", "values": ["0", "1", "2"],
         "valueTexts": ["2020", "2021", "2022"], "time": True},
        {"code": "g", "text": "Group", "values": ["a", "b", "c"]}]}
    fake = Fake(meta, cube(["a", "b"], [1.1, 2, 4, 5]), cube(["c"], [3, 6]))
    ds = fake.client.get("demo.px", {"Group": "*"}, last=2, max_cells=4, decimal=decimal)
    assert len(fake.calls) == 3
    assert fake.calls[1][3]["query"][0]["selection"]["values"] == ["1", "2"]
    assert fake.calls[2][3]["query"][1]["selection"]["values"] == ["c"]
    assert [r["value"] for r in ds] == [Decimal("1.1") if decimal else 1.1, 2, 3, 4, 5, 6]
    assert isinstance(ds.rows[1]["value"], Decimal if decimal else float)


@pytest.mark.parametrize("change", [{"size": [2]}, {"value": []}, {"id": ["t", "t"]}])
def test_invalid_cube(change: dict[str, Any]) -> None:
    with pytest.raises(NSOError):
        jsonstat.parse({**cube(["a"], [1, 2]), **change}, "x")


def test_no_time() -> None:
    with pytest.raises(SelectionError, match="time"):
        Fake({"title": "x", "variables": []}).client.get("x", last=2)


def test_spacing_and_retry() -> None:
    fake = Fake((429, {"Retry-After": "5"}, b""), [], [], min_interval=0, cache=False)
    fake.client.list()
    fake.client.list()
    assert [call[0] for call in fake.calls] == [0, 5, 6]
    fake = Fake(OSError(), (503, {}, b""), [])
    fake.client.list()
    assert [call[0] for call in fake.calls] == [0, 1.1, 3.1]


@pytest.mark.parametrize("status", [400, 404, 403])
def test_http_errors(status: int) -> None:
    fake = Fake((status, {}, b""))
    with pytest.raises(NotFoundError if status != 403 else NSOError) as error:
        fake.client.table("missing.px")
    assert error.value.status == status and len(fake.calls) == 1


def test_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = Fake("meta_cpi", "data_cpi_jsonstat2", (400, {}, b""))
    monkeypatch.setattr(cli, "Client", lambda lang: fake.client)
    assert cli.main(["get", CPI, "-s", "Суурь он=2015=100", "-s", "Бүлэг=0,1", "--last", "3"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("\ufeffСуурь он,Бүлэг,Сар,value")
    assert "2015=100,Ерөнхий индекс,2026-11," in out
    assert cli.main(["meta", "missing"]) == 1
    assert "HTTP 400" in capsys.readouterr().err


def test_ambiguity_and_time() -> None:
    from nso_mn import Table, Variable
    from nso_mn.client import _period, _time_axis

    var = Variable("g", "Group", ["a", "b", "c"], ["x", "x", "a"])
    assert var.codes_for("x") == ["a", "b"]
    with pytest.raises(SelectionError, match="a.*b"):
        var.code_for("x")
    assert var.code_for("a") == "a"
    for label in ["2024M01", "2024Q1", "2024-Q1", "2024 Q 1", "2024-01", "2024"]:
        assert _period(label).isoformat() == "2024-01-01"
    assert _period("2024Q4").month == 10
    group = Variable("g", "Group", ["2024"], ["2024"])
    base = Variable("b", "Суурь он", ["2015"], ["2015=100"])
    assert _time_axis(Table("", "", [group, base])) == (None, [])
    month = Variable("m", "Сар", ["a", "b"], ["2024M01", "2024M02"])
    assert _time_axis(Table("", "", [group, month])) == ("m", ["b", "a"])
    opaque = Variable("t", "T", ["2020", "2021"], ["A", "B"], time=True)
    assert _time_axis(Table("", "", [month, opaque])) == ("t", opaque.values)


def test_validation_and_http() -> None:
    from nso_mn import QueryError

    with pytest.raises(NSOError, match="categories"):
        Fake("meta_cpi", "data_cpi_jsonstat2").client.get(CPI, SELECT, last=2)
    with pytest.raises(QueryError):
        Fake("meta_cpi", (400, {}, b"")).client.get(CPI)
    fake = Fake((429, {"Retry-After": "999"}, b""), [])
    fake.client.list()
    assert fake.now == 60


def test_budget() -> None:
    from nso_mn import QueryTooLargeError

    fake = Fake("meta_cpi")
    plan = fake.client.estimate(CPI, SELECT, last=3, max_cells=2)
    assert (plan.cells, plan.requests) == (6, 4)
    assert plan.selection["Сар"] == ["2026-11", "2026-10", "2026-09"]
    with pytest.raises(QueryTooLargeError, match="6 cells"):
        fake.client.get(CPI, SELECT, last=3, max_cells=2, max_requests=3)
    assert len(fake.calls) == 1


@pytest.mark.parametrize("method,argument,response,ttl", [
    ("list", "", "nav_root", 86400), ("search", "индекс", "search_index", 86400),
    ("table", CPI, "meta_cpi", 3600)])
def test_cache(method: str, argument: str, response: str, ttl: int) -> None:
    fake = Fake(response, response, response)
    fetch = getattr(fake.client, method)
    fetch(argument)
    fake.now = ttl - 1
    fetch(argument)
    assert len(fake.calls) == 1
    fake.now = ttl
    fetch(argument)
    assert len(fake.calls) == 2
    fake.client.clear_cache()
    fetch(argument)
    assert len(fake.calls) == 3


def test_rich_results() -> None:
    fake = Fake("meta_cpi", "data_cpi_jsonstat2", "data_cpi_jsonstat2")
    ds = fake.client.get(CPI, SELECT, last=3, codes=True)
    raw = fixture("data_cpi_jsonstat2")
    assert ds.notes == raw["note"] + [c["raw"] for c in raw["extension"]["contact"]]
    assert ds.decimals == 1 and ds.source_url == fake.calls[1][2]
    assert ds.rows[4]["Бүлэг code"] == "1" and ds.rows[4]["status"] == ".."
    wide = ds.pivot("Бүлэг")
    assert len(wide) == 3 and wide[0]["Ерөнхий индекс"] is None
    fake.client.get(CPI, SELECT, last=3)
    assert len(fake.calls) == 2
    fake.now += 900
    fake.client.get(CPI, SELECT, last=3)
    assert len(fake.calls) == 3
    data, _ = jsonstat.parse(dict(cube(["a"], [1, 2]), status=[None, "p"]), "")
    assert data.rows[1]["status"] == "p"
    pd = pytest.importorskip("pandas")
    assert ds.to_pandas(dates=True).period.iloc[4] == pd.Timestamp("2026-10-01")


def test_cli_selection(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = Fake("meta_cpi", "data_cpi_jsonstat2")
    monkeypatch.setattr(cli, "Client", lambda lang: fake.client)
    for flags in [["-s", "Бүлэг=0", "-s", "Бүлэг=1"],
                  ["--select-json", json.dumps({"Бүлэг": SELECT["Бүлэг"]})]]:
        assert cli.main(["get", CPI, "-s", "Суурь он=0", "--last", "3",
                         "--wide", "Бүлэг", *flags]) == 0
        assert "Хүнсний бараа, ундаа, ус" in capsys.readouterr().out


def test_cache_max_bytes():
    empty = (200, {}, b"[]")
    fake = Fake(*([empty] * 6), cache_max_bytes=8)
    # Reading a does not change insertion order. Adding e evicts a.
    for key in "abcdaeba":
        assert fake.client.search(key) == []
    assert len(fake.calls) == 6
    assert fake.client._cache_bytes == 8
    fake.client.clear_cache()
    assert fake.client._cache_bytes == 0
    oversized = Fake(empty, empty, cache_max_bytes=7)
    for _ in range(2):
        oversized.client.search("q")
    assert len(oversized.calls) == 2


def test_cache_unbounded_default():
    fake = Fake(*([[]] * 10))
    for _ in range(2):
        for i in range(10):
            fake.client.search(str(i))
    assert len(fake.calls) == 10


def test_requests_overlap_but_starts_stay_spaced() -> None:
    import threading
    import time

    starts: list[float] = []

    class Slow:
        def request(self, method: str, url: str, body: bytes | None, headers: Any,
                    timeout: float) -> tuple[int, dict[str, str], bytes]:
            starts.append(time.monotonic())
            time.sleep(0.5)
            return 200, {}, b"[]"

    client = Client(transport=Slow(), cache=False)
    client._interval = 0.2  # the hosted MCP server lowers the public 1 s floor
    threads = [threading.Thread(target=client.list, args=(str(i),)) for i in range(4)]
    begin = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert time.monotonic() - begin < 1.7  # serialized would take 2 s
    gaps = [b - a for a, b in zip(sorted(starts), sorted(starts)[1:])]
    assert len(starts) == 4 and min(gaps) >= 0.15


def test_backoff_delays_an_already_reserved_slot() -> None:
    import threading
    import time

    starts: list[float] = []
    first = threading.Event()

    class Limited:
        def request(self, method: str, url: str, body: bytes | None, headers: Any,
                    timeout: float) -> tuple[int, dict[str, str], bytes]:
            starts.append(time.monotonic())
            if not first.is_set():
                first.set()
                return 429, {"Retry-After": "1"}, b""
            return 200, {}, b"[]"

    client = Client(transport=Limited(), cache=False, max_attempts=2)
    client._interval = 0.3
    begin = time.monotonic()
    a = threading.Thread(target=client.list, args=("a",))
    a.start()
    first.wait(2)
    b = threading.Thread(target=client.list, args=("b",))  # holds a slot near 0.3 s
    b.start()
    a.join()
    b.join()
    assert len(starts) == 3 and all(s - begin >= 0.95 for s in starts[1:])


def test_max_wait_fails_fast() -> None:
    fake = Fake((429, {"Retry-After": "60"}, b""), "nav_root")
    fake.client._max_wait = 15
    with pytest.raises(NSOError, match="rate limiting"):
        fake.client.list()
    assert len(fake.calls) == 1