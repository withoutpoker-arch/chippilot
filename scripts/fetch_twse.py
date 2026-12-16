import datetime
import json
import os
import re
import time
import requests

DATA_DIR = "data"
OUTPUT_FILE = os.path.join(DATA_DIR, "market_data.json")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


def parse_num(val):
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("+", "").strip()
    if s in ("", "--", "---", "N/A"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def find_latest_trading_data():
    """往前推算最多 10 天，找到證交所 T86 有公布資料的最近交易日"""
    now_tw = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    for delta in range(10):
        d = now_tw - datetime.timedelta(days=delta)
        ymd = d.strftime("%Y%m%d")
        url = (
            f"https://www.twse.com.tw/rwd/zh/fund/T86"
            f"?response=json&date={ymd}&selectType=ALLBUT0999"
        )
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            payload = resp.json()
            if payload.get("stat") == "OK" and payload.get("data"):
                return ymd, payload
        except Exception:
            pass
        time.sleep(0.4)
    raise RuntimeError("查無最近 10 天內證交所 T86 三大法人資料")


def fetch_stock_day_all():
    """抓取證交所當日所有上市股票收盤行情"""
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    rows = resp.json()
    price_map = {}
    for r in rows:
        code = str(r.get("Code", "")).strip()
        if not code:
            continue
        close_p = parse_num(r.get("ClosingPrice"))
        change_p = parse_num(r.get("Change"))
        dir_text = str(r.get("Change") or "")
        signed_change = -abs(change_p) if "-" in dir_text else abs(change_p)
        prev_close = close_p - signed_change if close_p > 0 else 0.0
        pct = (signed_change / prev_close * 100) if prev_close > 0 else 0.0
        vol_shares = parse_num(r.get("TradeVolume"))
        price_map[code] = {
            "name": str(r.get("Name", "")).strip(),
            "close": round(close_p, 2),
            "change": round(signed_change, 2),
            "changePct": round(pct, 2),
            "volumeLots": int(round(vol_shares / 1000)),
        }
    return price_map


def fetch_taiex_summary():
    """抓取證交所加權指數收盤、漲跌點數與漲跌幅"""
    # 1. 優先嘗試 FMTQIK 每日市場成交資訊
    try:
        url = "https://openapi.twse.com.tw/v1/exchangeReport/FMTQIK"
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        rows = resp.json()
        if isinstance(rows, list) and rows:
            latest = rows[-1]
            idx_val = parse_num(latest.get("TAIEX") or latest.get("ClosingPrice") or latest.get("Index"))
            chg_raw = str(latest.get("Change") or "")
            chg_val = parse_num(chg_raw)
            if "-" in chg_raw:
                chg_val = -abs(chg_val)
            if idx_val > 0:
                prev_val = idx_val - chg_val
                pct_val = round((chg_val / prev_val * 100), 2) if prev_val > 0 else 0.0
                return {
                    "date": str(latest.get("Date") or ""),
                    "index": round(idx_val, 2),
                    "change": round(chg_val, 2),
                    "changePct": pct_val,
                }
    except Exception as e:
        print("FMTQIK 抓取加權指數失敗，改試備援:", e)

    # 2. 備援嘗試 MI_INDEX 大盤統計資訊
    try:
        url_mi = "https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX"
        resp_mi = requests.get(url_mi, headers=HEADERS, timeout=15)
        resp_mi.raise_for_status()
        rows_mi = resp_mi.json()
        if isinstance(rows_mi, list):
            for r in rows_mi:
                idx_name = str(r.get("Index") or r.get("Name") or r.get("指數") or "")
                if "發行量加權股價指數" in idx_name or "TAIEX" in idx_name.upper():
                    idx_val = parse_num(r.get("ClosingIndex") or r.get("ClosingPrice") or r.get("收盤指數"))
                    dir_text = str(r.get("Direction") or r.get("漲跌") or "")
                    chg_val = parse_num(r.get("Change") or r.get("漲跌點數"))
                    if "-" in dir_text or "跌" in dir_text:
                        chg_val = -abs(chg_val)
                    if idx_val > 0:
                        prev_val = idx_val - chg_val
                        pct_val = round((chg_val / prev_val * 100), 2) if prev_val > 0 else 0.0
                        return {
                            "date": str(r.get("Date") or ""),
                            "index": round(idx_val, 2),
                            "change": round(chg_val, 2),
                            "changePct": pct_val,
                        }
    except Exception as e:
        print("MI_INDEX 抓取加權指數失敗:", e)

    return None


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    trade_date, t86 = find_latest_trading_data()
    price_map = fetch_stock_day_all()
    taiex_summary = fetch_taiex_summary()

    prev_data = {}
    if os.path.exists(OUTPUT_FILE):
        try:
            with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
                old = json.load(f)
                for item in old.get("stocks", []):
                    prev_data[item["code"]] = item
        except Exception:
            pass

    fields = t86.get("fields", [])

    def col_idx(keywords):
        for idx, name in enumerate(fields):
            if all(k in name for k in keywords):
                return idx
        return None

    idx_code = col_idx(["代號"]) or 0
    idx_name = col_idx(["名稱"]) or 1
    idx_foreign = col_idx(["外陸資買賣超股數"])
    if idx_foreign is None:
        idx_foreign = col_idx(["外資"]) or 4
    idx_trust = col_idx(["投信買賣超股數"])
    if idx_trust is None:
        idx_trust = col_idx(["投信"]) or 8
    idx_dealer_self = col_idx(["自營商買賣超股數(自行"])
    idx_dealer_hedge = col_idx(["自營商買賣超股數(避險"])
    idx_dealer_total = col_idx(["自營商買賣超股數"])

    stocks = []
    tot_foreign_lots = 0
    tot_trust_lots = 0
    tot_dealer_lots = 0

    for row in t86.get("data", []):
        code = str(row[idx_code]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue

        name = str(row[idx_name]).strip()
        f_lots = int(round(parse_num(row[idx_foreign]) / 1000))
        t_lots = int(round(parse_num(row[idx_trust]) / 1000))

        if idx_dealer_self is not None and idx_dealer_hedge is not None:
            d_lots = int(
                round((parse_num(row[idx_dealer_self]) + parse_num(row[idx_dealer_hedge])) / 1000)
            )
        elif idx_dealer_total is not None:
            d_lots = int(round(parse_num(row[idx_dealer_total]) / 1000))
        else:
            d_lots = 0

        tot_foreign_lots += f_lots
        tot_trust_lots += t_lots
        tot_dealer_lots += d_lots

        p_info = price_map.get(code, {})
        close_price = p_info.get("close", 0.0)
        change_val = p_info.get("change", 0.0)
        change_pct = p_info.get("changePct", 0.0)
        vol_lots = p_info.get("volumeLots", 0)

        old_item = prev_data.get(code, {})
        is_new_day = old_item.get("tradeDate") != trade_date
        f_streak = old_item.get("foreignStreak", 0)
        t_streak = old_item.get("trustStreak", 0)

        if is_new_day:
            f_streak = (f_streak + 1) if f_lots > 0 and f_streak >= 0 else (1 if f_lots > 0 else (-1 if f_lots < 0 else 0))
            t_streak = (t_streak + 1) if t_lots > 0 and t_streak >= 0 else (1 if t_lots > 0 else (-1 if t_lots < 0 else 0))

        history = list(old_item.get("history20d", []))
        day_entry = {
            "date": f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]}",
            "close": close_price,
            "foreign": f_lots,
            "trust": t_lots,
            "dealer": d_lots,
        }
        if is_new_day:
            history.append(day_entry)
            history = history[-20:]
        elif history:
            history[-1] = day_entry
        else:
            history = [day_entry]

        net5d_lots = sum(h.get("foreign", 0) + h.get("trust", 0) + h.get("dealer", 0) for h in history[-5:])
        concentration_5d = round((net5d_lots / vol_lots * 100), 1) if vol_lots > 0 else 0.0

        stocks.append({
            "code": code,
            "name": p_info.get("name") or name,
            "tradeDate": trade_date,
            "price": close_price,
            "change": change_val,
            "changePct": change_pct,
            "volumeLots": vol_lots,
            "foreignLots": f_lots,
            "trustLots": t_lots,
            "dealerLots": d_lots,
            "foreignStreak": f_streak,
            "trustStreak": t_streak,
            "concentration5d": concentration_5d,
            "history20d": history,
        })

    output = {
        "updatedAt": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S"),
        "tradeDate": f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:]}",
        "institutionalSummaryLots": {
            "foreign": tot_foreign_lots,
            "trust": tot_trust_lots,
            "dealer": tot_dealer_lots,
        },
        "taiex": taiex_summary,
        "stocks": stocks,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"Saved {len(stocks)} stocks for trade date {trade_date}, taiex={taiex_summary}")


if __name__ == "__main__":
    main()
