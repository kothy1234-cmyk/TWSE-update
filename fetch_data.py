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
    """清除千分位逗號與空白，轉為整數"""
    if not val:
        return 0
    s = str(val).replace(",", "").strip()
    try:
        return int(float(s))
    except ValueError:
        return 0

def get_latest_trading_date_twse() -> tuple[str, dict]:
    """往回找最近一個有交易資料的日期 (YYYYMMDD)，避免遇到假日或尚未公布"""
    now = datetime.now()
    for offset in range(7):
        d = now - timedelta(days=offset)
        date_str = d.strftime("%Y%m%d")
        url = f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&dayDate={date_str}&type=day"
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            data = resp.json()
            if data.get("stat") == "OK" and data.get("data"):
                print(f"[TWSE BFI82U] 成功取得日期: {date_str}")
                return date_str, data
        except Exception as e:
            print(f"[TWSE BFI82U] {date_str} 嘗試失敗: {e}")
        time.sleep(1)
    raise RuntimeError("連續 7 天皆無法取得證交所三大法人金額資料")

def fetch_twse_t86(date_str: str) -> list[dict]:
    """抓取證交所三大法人個股買賣超 (T86)"""
    url = f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={date_str}&selectType=ALLBUT0999"
    resp = requests.get(url, headers=HEADERS, timeout=20)
    data = resp.json()
    if data.get("stat") != "OK" or not data.get("data"):
        print(f"[TWSE T86] {date_str} 無資料")
        return []

    fields = data.get("fields", [])
    rows = data.get("data", [])

    # 動態比對欄位索引，防止證交所微調欄位名稱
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
        # 只保留純數字 4 碼的一般股票，過濾權證與部分特殊憑證
        if not re.fullmatch(r"\d{4}", code):
            continue

        foreign_lots = round(clean_int(r[idx_foreign]) / 1000)
        trust_lots = round(clean_int(r[idx_trust]) / 1000)
        dealer_self_lots = round(clean_int(r[idx_dealer_self]) / 1000)
        dealer_hedge_lots = round(clean_int(r[idx_dealer_hedge]) / 1000)

        stocks.append({
            "code": code,
            "name": name,
            "foreign_net": foreign_lots,           # 外資買賣超 (張)
            "trust_net": trust_lots,               # 投信買賣超 (張)
            "dealer_self_net": dealer_self_lots,   # 自營商自行買賣 (張)
            "dealer_hedge_net": dealer_hedge_lots, # 自營商避險 (張)
            "total_with_hedge": foreign_lots + trust_lots + dealer_self_lots + dealer_hedge_lots,
            "total_no_hedge": foreign_lots + trust_lots + dealer_self_lots,
        })

    # 依「剔除避險後的三大法人合計買超張數」排序，取前 100 檔買超 + 前 30 檔賣超減少 JSON 體積
    stocks.sort(key=lambda x: x["total_no_hedge"], reverse=True)
    return stocks[:100] + stocks[-30:]

def fetch_taifex_tx_oi(date_str: str) -> dict:
    """抓取期交所三大法人台指期 (TX) 未平倉淨口數"""
    dt = datetime.strptime(date_str, "%Y%m%d")
    query_date = dt.strftime("%Y/%m/%d")
    url = "https://www.taifex.com.tw/cht/3/futContractsDate"
    payload = {
        "queryType": "1",
        "doQuery": "1",
        "queryDate": query_date,
    }
    try:
        resp = requests.post(url, data=payload, headers=HEADERS, timeout=20)
        html = resp.text
        # 用正則解析「臺股期貨」區塊中的三大法人未平倉淨口數
        tx_section = html.split("臺股期貨")
        if len(tx_section) < 2:
            return {"foreign_tx_net_oi": None, "trust_tx_net_oi": None, "dealer_tx_net_oi": None}

        # 擷取 <td> 內的文字
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tx_section[1][:5000], flags=re.S)
        cleaned = [re.sub(r"<[^>]+>", "", c).replace(",", "").strip() for c in cells]

        # 簡易抽取「外資及陸資」、「投信」、「自營商」後面的第 11 個欄位 (多空未平倉淨口數)
        def extract_net_oi(label: str):
            for i, text in enumerate(cleaned):
                if label in text:
                    # 依期交所表格欄位順序：身分(0) -> 多方交易口數(1)... -> 多空未平倉口數淨額(11)
                    if i + 11 < len(cleaned):
                        return clean_int(cleaned[i + 11])
            return None

        return {
            "foreign_tx_net_oi": extract_net_oi("外資"),
            "trust_tx_net_oi": extract_net_oi("投信"),
            "dealer_tx_net_oi": extract_net_oi("自營商"),
        }
    except Exception as e:
        print(f"[TAIFEX] 抓取失敗: {e}")
        return {"foreign_tx_net_oi": None, "trust_tx_net_oi": None, "dealer_tx_net_oi": None}

def main():
    date_str, bfi_data = get_latest_trading_date_twse()
    time.sleep(1.5)

    # 解析大盤三大法人買賣超金額 (換算為億元)
    market_summary = {}
    for row in bfi_data.get("data", []):
        unit_name = row[0].strip()
        net_amount_billion = round(clean_int(row[3]) / 1e8, 2)
        market_summary[unit_name] = net_amount_billion

    stocks = fetch_twse_t86(date_str)
    time.sleep(1.5)
    futures = fetch_taifex_tx_oi(date_str)

    output = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "trade_date": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}",
        "market_summary_billion": market_summary, # 單位：億元
        "futures_net_oi": futures,                # 單位：口 (台指期 TX)
        "stocks": stocks,                         # 個股買賣超排行 (單位：張)
    }

    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"✅ 成功輸出 {out_path}，共 {len(stocks)} 檔個股。")

if __name__ == "__main__":
    main()
