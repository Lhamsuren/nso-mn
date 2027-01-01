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
                          "Сар": "2026-10", "value": None}
    assert all(row["value"] is None for row in ds)
    assert ds.to_records() == ds.rows
    raw = io.BytesIO()
    output = io.TextIOWrapper(raw, encoding="utf-8", newline="")
    ds.to_csv(output)
    output.flush()
    assert raw.getvalue().startswith("\ufeffСуурь он,Бүлэг,Сар,value\n".encode())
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
    fake = Fake((429, {"Retry-After": "5"}, b""), [], [], min_interval=0)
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
