import json
import os
import re
import time
from datetime import datetime, timedelta
import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

def clean_int(val: str) -> int:
    if not val:
        return 0
    s = str(val).replace(",", "").strip()
    try:
        return int(float(s))
    except ValueError:
        return 0

def clean_float(val: str) -> float:
    if not val:
        return 0.0
    s = str(val).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return 0.0

def get_latest_trading_date_twse() -> tuple[str, dict]:
    now = datetime.now()
    for offset in range(7):
        d = now - timedelta(days=offset)
        date_str = d.strftime("%Y%m%d")
        url = f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate={date_str}&type=day"
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            data = resp.json()
            if data.get("stat") == "OK" and data.get("data"):
                return date_str, data
        except Exception as e:
            print(f"[TWSE BFI82U] {date_str} 嘗試失敗: {e}")
        time.sleep(1)
    raise RuntimeError("連續 7 天皆無法取得證交所三大法人金額資料")

def fetch_taiex_close(date_str: str) -> dict:
    """抓取加權指數收盤點數與漲跌"""
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&date={date_str}&type=IND"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        data = resp.json()
        if data.get("stat") == "OK":
            for table in data.get("tables", []):
                for row in table.get("data", []):
                    if row and "發行量加權股價指數" in row[0]:
                        close_idx = clean_float(row[1])
                        sign = -1 if "-" in row[2] else 1
                        change = clean_float(row[3]) * sign
                        return {"close": close_idx, "change": round(change, 2)}
    except Exception as e:
        print(f"[TWSE MI_INDEX] 抓取加權指數失敗: {e}")
    return {"close": None, "change": None}

def fetch_twse_t86(date_str: str) -> list[dict]:
    url = f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={date_str}&selectType=ALLBUT0999"
    data = None
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=45)
            data = resp.json()
            break
        except Exception as e:
            print(f"[TWSE T86] 第 {attempt + 1} 次嘗試失敗: {e}")
            time.sleep(5)
    if not data:
        print(f"[TWSE T86] {date_str} 連續 3 次抓取失敗")
        return []

    fields = data.get("fields", [])
    rows = data.get("data", [])

    def find_idx(keyword: str, fallback: int) -> int:
        for i, f in enumerate(fields):
            if keyword in f:
                return i
        return fallback

    idx_code = 0
    idx_name = 1
    idx_foreign = find_idx("外陸資買賣超股數(不含外資自營商)", 4)
    idx_trust = find_idx("投信買賣超股數", 10)
    idx_dealer_self = find_idx("自營商買賣超股數(自行買賣)", 12)
    idx_dealer_hedge = find_idx("自營商買賣超股數(避險)", 15)

    stocks = []
    for r in rows:
        code = r[idx_code].strip()
        name = r[idx_name].strip()
        if not re.fullmatch(r"\d{4}", code):
            continue

        foreign_lots = round(clean_int(r[idx_foreign]) / 1000)
        trust_lots = round(clean_int(r[idx_trust]) / 1000)
        dealer_self_lots = round(clean_int(r[idx_dealer_self]) / 1000)
        dealer_hedge_lots = round(clean_int(r[idx_dealer_hedge]) / 1000)

        stocks.append({
            "code": code,
            "name": name,
            "foreign_net": foreign_lots,
            "trust_net": trust_lots,
            "dealer_self_net": dealer_self_lots,
            "dealer_hedge_net": dealer_hedge_lots,
            "total_with_hedge": foreign_lots + trust_lots + dealer_self_lots + dealer_hedge_lots,
            "total_no_hedge": foreign_lots + trust_lots + dealer_self_lots,
        })

    stocks.sort(key=lambda x: x["total_no_hedge"], reverse=True)
    return stocks[:100] + stocks[-30:]

import csv
import io

def fetch_taifex_tx_oi(date_str: str) -> dict:
    """改用期交所官方 CSV 下載介面抓取台指期 (TXF) 三大法人未平倉淨口數"""
    dt = datetime.strptime(date_str, "%Y%m%d")
    query_date = dt.strftime("%Y/%m/%d")
    url = "https://www.taifex.com.tw/cht/3/futContractsDateDown"
    payload = {
        "queryStartDate": query_date,
        "queryEndDate": query_date,
        "commodityId": "TXF",
    }
    result = {"foreign_tx_net_oi": None, "trust_tx_net_oi": None, "dealer_tx_net_oi": None}

    try:
        resp = requests.post(url, data=payload, headers=HEADERS, timeout=20)
        # 期交所 CSV 為 Big5 / cp950 編碼
        resp.encoding = "cp950"
        reader = csv.reader(io.StringIO(resp.text))
        rows = list(reader)

        if len(rows) < 2:
            print(f"[TAIFEX] {query_date} CSV 無資料")
            return result

        header = [h.strip() for h in rows[0]]
        # 動態尋找「身份別」與「多空未平倉口數淨額」欄位索引
        idx_identity = next((i for i, h in enumerate(header) if "身份別" in h), 2)
        idx_net_oi = next((i for i, h in enumerate(header) if "多空未平倉口數淨額" in h), 13)

        for r in rows[1:]:
            if len(r) <= max(idx_identity, idx_net_oi):
                continue
            identity = r[idx_identity].strip()
            net_oi = clean_int(r[idx_net_oi])
            if "外資" in identity:
                result["foreign_tx_net_oi"] = net_oi
            elif "投信" in identity:
                result["trust_tx_net_oi"] = net_oi
            elif "自營商" in identity:
                result["dealer_tx_net_oi"] = net_oi

        print(f"[TAIFEX] 成功取得 {query_date}: {result}")
        return result
    except Exception as e:
        print(f"[TAIFEX] 抓取失敗: {e}")
        return result

def main():
    date_str, bfi_data = get_latest_trading_date_twse()
    time.sleep(1)

    market_summary = {}
    for row in bfi_data.get("data", []):
        unit_name = row[0].strip()
        market_summary[unit_name] = round(clean_int(row[3]) / 1e8, 2)

    taiex = fetch_taiex_close(date_str)
    time.sleep(1)
    stocks = fetch_twse_t86(date_str)
    time.sleep(1)
    futures = fetch_taifex_tx_oi(date_str)

    output = {
        "updated_at": (datetime.now() + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S"),
        "trade_date": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}",
        "taiex": taiex,
        "market_summary_billion": market_summary,
        "futures_net_oi": futures,
        "stocks": stocks,
    }

    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"✅ 成功輸出 {out_path}，加權指數: {taiex['close']}，共 {len(stocks)} 檔個股。")

if __name__ == "__main__":
    main()
