"""
從臺灣證券交易所（證交所）官方網站抓取台股資料，存成 data/market.json 給網頁讀取。

抓取的資料：
  1. 發行量加權股價指數（加權指數）與漲跌
     來源：證交所「每日收盤行情」 https://www.twse.com.tw/zh/trading/historical/mi-index.html
  2. 大盤融資餘額（張數與金額）
     來源：證交所「融資融券彙總」 https://www.twse.com.tw/zh/trading/margin/mi-margn.html
  3. 大盤融資維持率（估算值）
     證交所沒有公布大盤融資維持率，這裡用上面兩份官方資料自己算：
       融資維持率 ≈ Σ(每檔股票融資餘額張數 × 1000 股 × 當日收盤價) ÷ 大盤融資金額 × 100%

只用 Python 內建模組，不需要安裝任何套件。
"""

import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.twse.com.tw/",
}

INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALLBUT0999&date={date}"
MARGIN_URL = "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&selectType=ALL&date={date}"

INDEX_PAGE = "https://www.twse.com.tw/zh/trading/historical/mi-index.html"
MARGIN_PAGE = "https://www.twse.com.tw/zh/trading/margin/mi-margn.html"


def get_json(url, tries=4):
    """抓 JSON；證交所偶爾會斷線或擋一下，失敗時等一會兒再試（最多 4 次）。"""
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            if attempt == tries:
                raise
            wait = 15 * attempt
            print(f"  連線失敗（{e}），{wait} 秒後重試…", file=sys.stderr)
            time.sleep(wait)


def clean(text):
    """去掉 HTML 標籤與空白。"""
    return re.sub(r"<[^>]+>", "", str(text)).strip()


def to_number(text):
    """把 "1,234.56" 這種字串轉成數字；無法轉換時回傳 None。"""
    s = clean(text).replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def tables_of(payload):
    """證交所的 JSON 把表格放在 tables（新格式）；舊格式則是 fieldsN / dataN。"""
    tables = list(payload.get("tables") or [])
    for key in list(payload.keys()):
        m = re.fullmatch(r"fields(\d*)", key)
        if m:
            tables.append({
                "title": payload.get("title" + m.group(1)) or payload.get("subtitle" + m.group(1), ""),
                "fields": payload[key],
                "data": payload.get("data" + m.group(1), []),
            })
    return [t for t in tables if t.get("fields") and t.get("data")]


def find_index(payload):
    """在每日收盤行情裡找到「發行量加權股價指數」那一列。"""
    for t in tables_of(payload):
        fields = [clean(f) for f in t["fields"]]
        if "收盤指數" not in fields:
            continue
        for row in t["data"]:
            if clean(row[0]) == "發行量加權股價指數":
                rec = dict(zip(fields, row))
                close = to_number(rec.get("收盤指數"))
                points = to_number(rec.get("漲跌點數")) or 0.0
                sign = clean(rec.get("漲跌(+/-)", ""))
                if sign == "-":
                    points = -abs(points)
                pct = to_number(rec.get("漲跌百分比(%)"))
                if pct is not None and sign == "-":
                    pct = -abs(pct)
                return {"close": close, "change": points, "change_pct": pct}
    return None


def find_prices(payload):
    """每檔股票的收盤價：{代號: 收盤價}。"""
    prices = {}
    for t in tables_of(payload):
        fields = [clean(f) for f in t["fields"]]
        if "證券代號" in fields and "收盤價" in fields:
            ci, pi = fields.index("證券代號"), fields.index("收盤價")
            for row in t["data"]:
                p = to_number(row[pi])
                if p:
                    prices[clean(row[ci])] = p
    return prices


def find_margin(payload):
    """大盤信用交易統計 + 每檔股票的融資今日餘額（張）。"""
    summary, per_stock = {}, {}
    for t in tables_of(payload):
        fields = [clean(f) for f in t["fields"]]
        if fields and fields[0] == "項目":
            # 信用交易統計：融資(交易單位)、融券(交易單位)、融資金額(仟元)
            for row in t["data"]:
                rec = dict(zip(fields, row))
                summary[clean(row[0])] = {
                    "prev": to_number(rec.get("前日餘額")),
                    "today": to_number(rec.get("今日餘額")),
                }
        elif "代號" in fields and "今日餘額" in fields:
            # 個股表的第一個「今日餘額」是融資，第二個是融券
            ci, bi = fields.index("代號"), fields.index("今日餘額")
            for row in t["data"]:
                bal = to_number(row[bi])
                if bal:
                    per_stock[clean(row[ci])] = bal
    return summary, per_stock


def pick(summary, keyword):
    for name, v in summary.items():
        if keyword in name:
            return v
    return None


def fetch_day(day):
    ymd = day.strftime("%Y%m%d")
    idx_payload = get_json(INDEX_URL.format(date=ymd))
    if idx_payload.get("stat") != "OK":
        return None
    index = find_index(idx_payload)
    if not index:
        return None
    time.sleep(3)  # 對證交所客氣一點，避免太快連續請求

    mg_payload = get_json(MARGIN_URL.format(date=ymd))
    margin = None
    maintenance = None
    if mg_payload.get("stat") == "OK":
        summary, per_stock = find_margin(mg_payload)
        lots = pick(summary, "融資(交易單位)")
        amount = pick(summary, "融資金額")
        if amount and amount.get("today"):
            margin = {
                "amount_thousand": amount["today"],
                "amount_prev_thousand": amount.get("prev"),
                "lots": lots and lots.get("today"),
                "lots_prev": lots and lots.get("prev"),
            }
            prices = find_prices(idx_payload)
            market_value = sum(bal * 1000 * prices[code] for code, bal in per_stock.items() if code in prices)
            covered = sum(1 for code in per_stock if code in prices)
            if market_value > 0:
                maintenance = {
                    "ratio_pct": round(market_value / (amount["today"] * 1000) * 100, 2),
                    "stocks_counted": covered,
                    "stocks_total": len(per_stock),
                }

    return {
        "date": day.strftime("%Y-%m-%d"),
        "taiex": index,
        "margin": margin,
        "maintenance_estimate": maintenance,
    }


def main():
    today = datetime.now(TAIPEI).date()
    # 遇到假日或資料還沒公布時，往前找最近一個有資料的交易日。
    # 加權指數收盤後就有；融資資料證交所比較晚才公布，還沒公布時先沿用前一個交易日的融資數字。
    result = None
    for back in range(0, 10):
        day = today - timedelta(days=back)
        if day.weekday() >= 5:
            continue
        try:
            r = fetch_day(day)
        except Exception as e:  # 連不上證交所時，往前找也沒用，這次先放棄，下次排程再試
            print(f"{day}: 抓取失敗 {e}，這次先不更新", file=sys.stderr)
            return 1
        time.sleep(3)
        if not r:
            print(f"{day}: 沒有資料，往前一天找")
            continue
        if result is None:
            result = r
        if r["margin"]:
            result["margin"] = r["margin"]
            result["maintenance_estimate"] = r["maintenance_estimate"]
            result["margin_date"] = r["date"]
            break
        print(f"{day}: 融資資料還沒公布，往前一天找")
    if not result or not result.get("margin"):
        print("找不到最近的完整資料，不更新檔案", file=sys.stderr)
        return 1

    result["sources"] = {
        "taiex": {"name": "臺灣證券交易所｜每日收盤行情", "url": INDEX_PAGE},
        "margin": {"name": "臺灣證券交易所｜融資融券彙總", "url": MARGIN_PAGE},
    }
    try:
        with open("data/market.json", encoding="utf-8") as f:
            old = json.load(f)
        old.pop("updated_at", None)
        if old == result:
            print("資料沒有變化，不更新檔案")
            return 0
    except (OSError, ValueError):
        pass
    result["updated_at"] = datetime.now(TAIPEI).strftime("%Y-%m-%d %H:%M")

    with open("data/market.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
