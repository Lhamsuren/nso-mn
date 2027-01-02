# nso-mn

A Python 3.10+ client for the Mongolian National Statistics Office's [PxWeb catalogue](https://data.1212.mn/). The core client uses only the standard library.

```sh
pip install nso-mn            # core, no dependencies
pip install "nso-mn[pandas]"  # with DataFrame support
```

[![Open the inflation example in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/Lhamsuren/nso-mn/blob/main/examples/inflation.ipynb)

## Quickstart

Download the most recent 12 months of the national consumer price index.

```python
from nso_mn import Client
client = Client()
path = "Economy, environment/Consumer Price Index/DT_NSO_0600_001V3.px"
data = client.get(path, {"Суурь он": "2023=100", "Бүлэг": "Ерөнхий индекс"}, last=12)
data.to_csv("cpi.csv")
```

Each row contains one label per dimension and a numeric `value`. Missing cells are `None`. Pass `decimal=True` to `get` for Decimal values. Iterate over `data`, call `data.to_records()`, or use `data.to_pandas()` with the extra installed.

## Estimate before downloading

```python
plan = client.estimate(path, {"Бүлэг": "0"}, last=12)
print(plan.cells, plan.requests, plan.selection)
```

Estimates use metadata only. A download needing more than `max_requests=50` planned POSTs raises `QueryTooLargeError` before sending any. Retries are counted separately. Narrow the selection or use `last` to reduce the estimate.

## Notes, status and codes

Use `data.notes`, `data.decimals` and `data.source_url` for context. When supplied, `status` appears alongside `value`. For example, discontinued CPI series can have `..` and a missing value. Pass `codes=True` to keep category codes in separate columns. Use `data.pivot("Бүлэг")` for wide values or `data.to_pandas(dates=True)` for period starts (unparsed labels become `NaT`).

## Discover tables

```python
for node in client.list():
    print(node.path, node.text)
for hit in client.search("индекс"):
    print(hit.path, hit.title)
table = client.table(path)
for variable in table.variables:
    print(variable.code, variable.value_texts[:5])
```

Search matches whole words. Use `Client("en")` for English. Paths use raw IDs, with no URL escaping. `client.walk(folder)` lazily visits all tables below a folder, one folder request at a time.

Select variables by code or display text and categories by code, label or a list of either. Exact codes take precedence. Ambiguous labels raise `SelectionError`. Use `variable.codes_for(label)` to see matching codes. Omitted variables and `"*"` select all categories. `last=N` keeps the newest N selected periods in server order. The client checks the time flag, then checks temporal variable names with parseable labels such as `2024`, `2024M01`, `2024-01`, `2024Q1`, `2024-Q1`, `2024 Q 1` or ISO dates. For a flagged axis with unrecognised periods it keeps metadata order and assumes newest first.

## Command line

```sh
nso-mn ls "Economy, environment"
nso-mn search индекс
nso-mn --lang en search price index
nso-mn meta "Economy, environment/Consumer Price Index/DT_NSO_0600_001V3.px"
nso-mn get "Economy, environment/Consumer Price Index/DT_NSO_0600_001V3.px" -s "Суурь он=2023=100" -s "Бүлэг=Ерөнхий индекс" --last 12 -o cpi.csv
```

Omit `-o` to write CSV to stdout. CSV includes a UTF-8 BOM for Excel. Repeat `-s` to append categories. For embedded commas use `--select-json '{"Бүлэг":["Хүнсний бараа, ундаа, ус"]}'`. Add `--wide Бүлэг` to pivot values.

## Use without installing

Connect to `https://mongoldata.cloud/mcp` without an API key.

- **Claude.ai** — Settings → Connectors → Add custom connector → enter the URL.
- **ChatGPT** — Settings → Apps/Connectors → Developer mode → Create → enter the URL → No authentication. Availability depends on your plan.
- **Claude Code** — run `claude mcp add --transport http nso-mn https://mongoldata.cloud/mcp`.

The public service shares a daily limit across users. Keep requests small and use the local client for bulk downloads. The app caches queries and results in memory and logs timing and status without query text or IP addresses. Search terms and selections may reach NSO. Avoid sending sensitive information.

This project is independent and is not affiliated with NSO. Credit NSO / 1212.mn for the data (CC BY 4.0).

### Hosting

Run `nso-mn-mcp --http` for local HTTP on `127.0.0.1:8000`. For deployment, build with `docker build -t nso-mn-mcp:0.3.2 .` and run `TAG=0.3.2 docker compose -f deploy/compose.yml up -d`. Configure host nginx to forward HTTPS requests for `/mcp` to `http://127.0.0.1:8292/mcp`, preserve the original Host and Origin, and disable access logging for this route. Check `/healthz` locally.

Each process allows 5,000 result cache misses per UTC day by default. Set `NSO_MN_DAILY_MISSES` to adjust this. Restarts clear the counter and caches.

## Use with Claude / MCP

Install uv and use Python 3.11+ for the MCP SDK. Add this to Claude Desktop's configuration and restart Claude.

```json
{
  "mcpServers": {
    "nso-mn": {
      "command": "uvx",
      "args": ["--from", "nso-mn[mcp]", "nso-mn-mcp"]
    }
  }
}
```

For Claude Code, run

```sh
claude mcp add nso-mn -- uvx --from "nso-mn[mcp]" nso-mn-mcp
```

Use `search_tables` with whole words in Mongolian or English, then `describe_table` for codes and `get_data` for up to 5,000 cells. Follow `next_offset` until null. Each page contains up to 500 rows and about 32 KiB. Cite `source`. [server.json](server.json) is the MCP Registry manifest.

<!-- mcp-name: io.github.Lhamsuren/nso-mn -->

## Responsible use

Reuse a client. Set `Client(cache_max_bytes=32 << 20)` to limit cached response bodies to 32 MiB. By default there is no total byte limit. In-memory cache lifetimes are 24 hours for listings and searches, one hour for metadata and 15 minutes for data. Use `client.clear_cache()` to refresh or `Client(cache=False)` to disable caching. Requests are spaced at least 1.1 seconds apart by default, with a minimum setting of one second per client. Network failures, HTTP 429 and 5xx responses trigger backoff with up to three attempts. Each response is limited to 50 MiB.

Above `max_cells=100_000`, the client splits POSTs along the largest remaining non-time dimension, then time if necessary. It merges the rows in memory in dimension order. Narrow your selection for large tables and lower the limit if the server rejects a large request.

## Attribution

The code uses the MIT licence. Data is licensed under CC BY 4.0. Credit NSO / 1212.mn using `data.source` and indicate any changes.

> Source: National Statistics Office of Mongolia (1212.mn), CC BY 4.0

## Монгол хэлээр

📘 **[Монгол хэлээрх бүрэн заавар](docs/zaavar.md)** · 📓 **[Инфляцын жишээ (Colab)](https://colab.research.google.com/github/Lhamsuren/nso-mn/blob/main/examples/inflation.ipynb)**

`nso-mn` сангаар Үндэсний статистикийн хорооны 1212.mn сайтаас хүснэгт хайж, өгөгдлийг CSV файлаар татаж болно. Монгол хэл анхдагч тохиргоо тул `nso-mn search индекс` гэж бүтэн үгээр хайна. Дээрх жишээ нь хэрэглээний үнийн ерөнхий индексийн сүүлийн 12 сарын мэдээллийг татна. Өгөгдлийг ашиглахдаа CC BY 4.0 лицензийн дагуу эх сурвалжийг ҮСХ, 1212.mn гэж дурдана.

Claude болон бусад MCP клиентээр 1212.mn-ийн хүснэгтийг монгол, англи хэлээр хайж болно. Дээрх тохиргоог ашиглаад эхлээд хүснэгтийн ангиллын кодыг шалгаж, дараа нь нэг удаад 5,000 хүртэлх нүдний өгөгдөл авна.
