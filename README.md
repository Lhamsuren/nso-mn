# nso-mn

A Python 3.10+ client for the Mongolian National Statistics Office's [PxWeb catalogue](https://data.1212.mn/). The core client uses only the standard library.

Install with `python -m pip install -e .` from this checkout. Use `python -m pip install -e ".[pandas]"` for DataFrame support.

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

Select variables by code or display text and categories by code, label or a list of either. Exact codes take precedence. Omitted variables and `"*"` select all categories. `last=N` keeps the newest N selected periods in server order. The client checks the time flag, then looks for years, ISO months, quarters like 2025-Q1 or ISO dates. For a flagged axis with unrecognised periods it assumes newest first.

## Command line

```sh
nso-mn ls "Economy, environment"
nso-mn search индекс
nso-mn --lang en search price index
nso-mn meta "Economy, environment/Consumer Price Index/DT_NSO_0600_001V3.px"
nso-mn get "Economy, environment/Consumer Price Index/DT_NSO_0600_001V3.px" -s "Суурь он=2023=100" -s "Бүлэг=Ерөнхий индекс" --last 12 -o cpi.csv
```

Omit `-o` to write CSV to stdout. CSV includes a UTF-8 BOM for Excel. Commas separate categories in the CLI, so use codes for labels containing commas.

## Responsible use

Reuse a client. Requests are spaced at least 1.1 seconds apart by default, with a minimum setting of one second per client. Network failures, HTTP 429 and 5xx responses trigger backoff with up to three attempts. Each response is limited to 50 MiB.

Above `max_cells=100_000`, the client splits POSTs along the largest remaining non-time dimension, then time if necessary. It merges the rows in memory in dimension order. Narrow your selection for large tables and lower the limit if the server rejects a large request.

## Attribution

The code uses the MIT licence. Data is licensed under CC BY 4.0. Credit NSO / 1212.mn using `data.source` and indicate any changes.

> Source: National Statistics Office of Mongolia (1212.mn), CC BY 4.0

## Монгол хэлээр

`nso-mn` сангаар Үндэсний статистикийн хорооны 1212.mn сайтаас хүснэгт хайж, өгөгдлийг CSV файлаар татаж болно. Монгол хэл анхдагч тохиргоо тул `nso-mn search индекс` гэж бүтэн үгээр хайна. Дээрх жишээ нь хэрэглээний үнийн ерөнхий индексийн сүүлийн 12 сарын мэдээллийг татна. Өгөгдлийг ашиглахдаа CC BY 4.0 лицензийн дагуу эх сурвалжийг ҮСХ, 1212.mn гэж дурдана.
