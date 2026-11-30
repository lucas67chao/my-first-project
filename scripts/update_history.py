"""
建立／更新台股歷史資料 data/history.json，給網頁畫走勢圖用。全部來自臺灣證券交易所（證交所）官方資料。

每一天的資料：
  o, h, l, c   加權指數 開盤、最高、最低、收盤
               來源：證交所「發行量加權股價指數歷史資料」(MI_5MINS_HIST)，一次抓一個月
  amount       大盤成交金額（億元）
               來源：證交所「市場成交資訊」(FMTQIK)，一次抓一個月
  margin       大盤融資餘額（億元）
  maint        大盤融資維持率估算（%），算法與 fetch_market.py 相同
               來源：證交所「融資融券彙總」(MI_MARGN) ＋「每日收盤行情」(MI_INDEX)，每天各抓一次

第一次執行會補抓過去的資料（需要一段時間，因為要對證交所放慢速度）；
之後每天執行只會抓還沒有的日期。中途中斷也沒關係，下次會從缺的地方繼續。
"""

import json
import os
import sys
import time
from datetime import date, datetime, timedelta

from fetch_market import (
    INDEX_URL, MARGIN_URL, TAIPEI, clean, find_margin, find_prices, get_json, pick, tables_of, to_number,
)

HISTORY_FILE = "data/history.json"
OHLC_MONTHS = 14          # K 線抓幾個月（多抓一些，才算得出 120 日均線）
MARGIN_DAYS = 400         # 融資餘額／維持率最多回補幾個日曆天
MAX_DAY_FETCHES = int(os.environ.get("MAX_DAY_FETCHES", "400"))  # 每次執行最多補幾天，避免跑太久
PAUSE = 3.5               # 每次請求之間停幾秒，對證交所客氣一點

OHLC_URLS = [
    "https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?response=json&date={ym}01",
    "https://www.twse.com.tw/indicesReport/MI_5MINS_HIST?response=json&date={ym}01",
]
FMTQIK_URLS = [
    "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json&date={ym}01",
    "https://www.twse.com.tw/exchangeReport/FMTQIK?response=json&date={ym}01",
]


def roc_to_iso(text):
    """民國日期 "115/11/27" → "2026-11-27"。"""
    y, m, d = clean(text).split("/")
    return f"{int(y) + 1911:04d}-{int(m):02d}-{int(d):02d}"


def get_first_ok(urls, ym):
    for url in urls:
        try:
            payload = get_json(url.format(ym=ym))
            time.sleep(PAUSE)
            if payload.get("stat") == "OK":
                return payload
            print(f"  {url.format(ym=ym)} → {payload.get('stat')}")
        except Exception as e:
            print(f"  {url.format(ym=ym)} 失敗：{e}")
            time.sleep(PAUSE)
    return None


def rows(payload):
    for t in tables_of(payload):
        fields = [clean(f) for f in t["fields"]]
        for row in t["data"]:
            yield dict(zip(fields, row))


def month_list(today):
    y, m = today.year, today.month
    out = []
    for _ in range(OHLC_MONTHS):
        out.append(f"{y:04d}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


def load():
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"days": {}, "done_months": []}


def save(hist):
    days = dict(sorted(hist["days"].items()))
    out = {
        "updated_at": datetime.now(TAIPEI).strftime("%Y-%m-%d %H:%M"),
        "note": "o/h/l/c=加權指數開高低收；amount=成交金額(億元)；margin=融資餘額(億元)；maint=融資維持率估算(%)",
        "sources": {
            "ohlc": "https://www.twse.com.tw/zh/indices/taiex/mi-5min-hist.html",
            "amount": "https://www.twse.com.tw/zh/trading/historical/fmtqik.html",
            "margin": "https://www.twse.com.tw/zh/trading/margin/mi-margn.html",
            "prices": "https://www.twse.com.tw/zh/trading/historical/mi-index.html",
        },
        "done_months": sorted(set(hist["done_months"])),
        "days": days,
    }
    tmp = HISTORY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, HISTORY_FILE)


def update_months(hist, today):
    this_month = today.strftime("%Y%m")
    prev = (today.replace(day=1) - timedelta(days=1)).strftime("%Y%m")
    for ym in month_list(today):
        # 已完整抓過的月份就跳過；本月和上個月每次都重抓（可能有新資料）
        if ym in hist["done_months"] and ym not in (this_month, prev):
            continue
        print(f"抓 {ym} 的指數與成交金額")
        ohlc = get_first_ok(OHLC_URLS, ym)
        vol = get_first_ok(FMTQIK_URLS, ym)
        if ohlc:
            for r in rows(ohlc):
                if "開盤指數" not in r:
                    continue
                d = hist["days"].setdefault(roc_to_iso(r["日期"]), {})
                d.update(o=to_number(r["開盤指數"]), h=to_number(r["最高指數"]),
                         l=to_number(r["最低指數"]), c=to_number(r["收盤指數"]))
        if vol:
            for r in rows(vol):
                if "成交金額" not in r:
                    continue
                amt = to_number(r["成交金額"])
                if amt is not None:
                    hist["days"].setdefault(roc_to_iso(r["日期"]), {})["amount"] = round(amt / 1e8, 2)
        if ohlc and vol and ym not in (this_month, prev):
            hist["done_months"].append(ym)
        save(hist)


def margin_for(day_iso):
    ymd = day_iso.replace("-", "")
    mg = get_json(MARGIN_URL.format(date=ymd))
    time.sleep(PAUSE)
    if mg.get("stat") != "OK":
        return None
    summary, per_stock = find_margin(mg)
    amount = pick(summary, "融資金額")
    if not amount or not amount.get("today"):
        return None
    result = {"margin": round(amount["today"] / 1e5, 2)}  # 仟元 → 億元
    idx = get_json(INDEX_URL.format(date=ymd))
    time.sleep(PAUSE)
    if idx.get("stat") == "OK":
        prices = find_prices(idx)
        mv = sum(bal * 1000 * prices[c] for c, bal in per_stock.items() if c in prices)
        if mv > 0:
            result["maint"] = round(mv / (amount["today"] * 1000) * 100, 2)
    return result


def update_margin(hist, today):
    cutoff = (today - timedelta(days=MARGIN_DAYS)).isoformat()
    todo = [d for d, v in sorted(hist["days"].items(), reverse=True)  # 新的日期先補
            if d >= cutoff and v.get("c") is not None and ("margin" not in v or "maint" not in v)]
    print(f"需要補融資資料的交易日：{len(todo)} 天（本次最多 {MAX_DAY_FETCHES} 天）")
    fails = 0
    for i, day_iso in enumerate(todo[:MAX_DAY_FETCHES], 1):
        try:
            r = margin_for(day_iso)
            fails = 0
        except Exception as e:
            print(f"  {day_iso} 失敗：{e}")
            fails += 1
            if fails >= 2:
                print("  連續失敗，證交所可能暫時連不上，下次排程再補")
                break
            continue
        if r:
            hist["days"][day_iso].update(r)
            print(f"  {day_iso} 融資 {r.get('margin')} 億，維持率 {r.get('maint')}%")
        if i % 10 == 0:
            save(hist)
    save(hist)


def main():
    os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    today = datetime.now(TAIPEI).date()
    hist = load()
    update_months(hist, today)
    update_margin(hist, today)
    print(f"完成，共 {len(hist['days'])} 個交易日")
    return 0


if __name__ == "__main__":
    sys.exit(main())
