# nso-mn: 1212.mn-ийн өгөгдлийг кодоор татах заавар

`nso-mn` нь Үндэсний статистикийн хорооны (ҮСХ) [1212.mn](https://www.1212.mn) сайтын нээлттэй API-аас хүснэгт хайж, өгөгдлийг нь татах үнэгүй, нээлттэй эхийн Python сан юм. 1212-ын API-д байгаа бүх хүснэгтэд хандана.

## Суулгахгүйгээр ашиглах

Холбох хаяг нь `https://mongoldata.cloud/mcp`. API түлхүүр хэрэггүй.

- **Claude.ai** — Settings → Connectors → Add custom connector хэсэгт хаягаа оруулна.
- **ChatGPT** — Settings → Apps/Connectors → Developer mode → Create хэсэгт хаягаа оруулаад No authentication сонгоно. Энэ боломж таны багцаас хамаарна.
- **Claude Code** — `claude mcp add --transport http nso-mn https://mongoldata.cloud/mcp` командыг ажиллуулна.

Өдрийн хязгаар бүх хэрэглэгчид дундынх тул их хэмжээний өгөгдөл татах бол санг өөрийн компьютерт суулгаарай. Сервер хүсэлт, хариуг санах ойд түр хадгалдаг. Хүсэлтийн агуулга, IP хаягийг бүртгэдэггүй. Хайх үг, сонголтыг ҮСХ руу дамжуулж болох тул хувийн мэдээлэл бүү оруулаарай.

Энэ бол ҮСХ-ноос хараат бус төсөл. Өгөгдлийг ашиглахдаа ҮСХ / 1212.mn гэж эх сурвалжаа дурдана уу (CC BY 4.0).

## 1. Суулгах

```sh
pip install "nso-mn[pandas]"
```

Python 3.10 ба түүнээс дээш хувилбар хэрэгтэй. Google Colab дээр шууд ажиллана: [жишээ notebook нээх](https://colab.research.google.com/github/Lhamsuren/nso-mn/blob/main/examples/inflation.ipynb).

## 2. Хүснэгт хайх

```python
from nso_mn import Client

client = Client()              # монгол хэлээр; англиар бол Client("en")
for hit in client.search("цалин")[:5]:
    print(hit.path, "—", hit.title)
```

Хайлт **бүтэн үгээр** ажиллана: `инфляц` олдоно, `инфл` олдохгүй. Олдохгүй бол өөр үг, эсвэл англиар (`Client("en").search("wage")`) хайгаарай. Хүснэгтийн дугаараар (`DT_NSO_0600_010V1`) ч хайж болно.

## 3. Хүснэгтийн бүтцийг харах

```python
path = "Economy, environment/Consumer Price Index/DT_NSO_0600_010V1.px"
table = client.table(path)
for v in table.variables:
    print(v.text, len(v.values), v.value_texts[:3])
```

## 4. Өгөгдөл татах

```python
data = client.get(path, {"Суурь он": "2023=100", "Бүлэг": "Ерөнхий индекс"}, last=12)
df = data.to_pandas(dates=True)   # pandas хүснэгт
data.to_csv("inflyats.csv")       # Excel-д кирилл зөв харагдана
```

- `last=12` — хамгийн сүүлийн 12 хугацаа (сар, улирал эсвэл он).
- Сонгоогүй хэмжигдэхүүн бүх утгаараа орно.
- Утгыг нэрээр нь (`"Ерөнхий индекс"`) эсвэл кодоор нь (`"0"`) өгнө. Буруу бичвэл ойролцоо утгыг санал болгоно.
- Хоосон нүд `None` байна, тэг биш. ҮСХ-ны тэмдэг (`..` гэх мэт) `status` баганад гарна.
- Том хүснэгтийг татахаас өмнө `client.estimate(path, ...)` гэж хэдэн нүд болохыг шалгаарай.

## 5. Командын мөрөөс

```sh
nso-mn search инфляц
nso-mn meta "Economy, environment/Consumer Price Index/DT_NSO_0600_010V1.px"
nso-mn get "Economy, environment/Consumer Price Index/DT_NSO_0600_010V1.px" -s "Суурь он=2023=100" -s "Бүлэг=Ерөнхий индекс" --last 12 -o inflyats.csv
```

## 6. Claude-оос асуух (MCP)

Claude Code дээр:

```sh
claude mcp add nso-mn -- uvx --from "nso-mn[mcp]" nso-mn-mcp
```

Тэгээд «Сүүлийн 2 жилийн хүнсний инфляцыг харуул» гэж асуухад Claude 1212-оос хүснэгтээ өөрөө хайж, тоог эх сурвалжийн хамт хариулна. Claude Desktop-ийн тохиргоог [README](../README.md#use-with-claude--mcp)-ээс харна уу. MCP-д Python 3.11+ хэрэгтэй.

## 7. 1212-ыг хүндэтгэх

Сан хүсэлт бүрийн хооронд 1.1 секунд хүлээж, давтагдсан хүсэлтийг санах ойд хадгалдаг. Олон мянган хүснэгтийг зэрэг татах гэж оролдохгүй байхыг хүсье.

## Эх сурвалж ба лиценз

Өгөгдөл: Үндэсний статистикийн хороо, 1212.mn, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) — ашиглахдаа эх сурвалжийг дурдана уу (`data.source`). Код: MIT лиценз.

Алдаа олсон, санал байвал: <https://github.com/Lhamsuren/nso-mn/issues>
