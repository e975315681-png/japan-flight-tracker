import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

# === 基本設定 ===
TAIPEI_TZ = timezone(timedelta(hours=8))
OUTPUT_PATH = Path("docs/flights.json")

DEPARTURE_AIRPORTS = "TPE,TSA"   # 桃園 + 松山
END_DATE_LIMIT = "2027-02-28"    # 最晚出發日上限
TARGET_MONTHS = [
    (2026, 12),
    (2027, 1),
    (2027, 2),
]

# Google Travel Explore 國家／地區代碼
COUNTRIES = {
    "JP": {"name": "日本", "area_id": "/m/03_3d"},
    "KR": {"name": "韓國", "area_id": "/m/06qd3"},
    "TH": {"name": "泰國", "area_id": "/m/07f1x"},
}

# 可透過 GitHub Actions 手動觸發時調整
TRAVEL_DURATION = int(os.getenv("TRAVEL_DURATION", "2"))  # 1=週末, 2=約1週, 3=2週
STOPS = int(os.getenv("STOPS", "1"))                      # 0=不限, 1=僅直飛, 2=1轉機以內
TARGET_COUNTRIES_ENV = os.getenv("TARGET_COUNTRIES", "ALL").strip().upper()


def get_account_quota(api_key: str) -> dict:
    """查詢 SerpApi 剩餘額度（官方 Account API，完全免費不扣次）"""
    try:
        resp = requests.get(
            "https://serpapi.com/account.json",
            params={"api_key": api_key},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "plan": data.get("plan_name", "Free"),
            "searches_left": data.get("plan_searches_left"),
            "searches_per_month": data.get("searches_per_month"),
        }
    except Exception as e:
        print(f"[Warning] 無法取得額度資訊: {e}")
        return {}


def load_previous_prices() -> dict:
    """讀取上一次各「國家+城市+月份」的最低價，用來計算漲跌"""
    if not OUTPUT_PATH.exists():
        return {}
    try:
        old_data = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        prev_map = {}
        for item in old_data.get("flights", []):
            c_code = item.get("country_code", "JP")
            key = f"{c_code}_{item.get('city')}_{item.get('query_month')}"
            prev_map[key] = item.get("price")
        return prev_map
    except Exception:
        return {}


def calc_days(start_str: str, end_str: str):
    try:
        d1 = datetime.strptime(start_str, "%Y-%m-%d")
        d2 = datetime.strptime(end_str, "%Y-%m-%d")
        return (d2 - d1).days + 1
    except Exception:
        return None


def fetch_country_month_deals(
    api_key: str, country_code: str, country_info: dict, year: int, month: int
) -> list:
    params = {
        "engine": "google_travel_explore",
        "departure_id": DEPARTURE_AIRPORTS,
        "arrival_area_id": country_info["area_id"],
        "month": month,
        "travel_duration": TRAVEL_DURATION,
        "stops": STOPS,
        "currency": "TWD",
        "hl": "zh-tw",
        "gl": "tw",
        "api_key": api_key,
    }
    print(f"正在查詢 [{country_info['name']}] {year}-{month:02d} 機票...")
    resp = requests.get("https://serpapi.com/search.json", params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    if "error" in data:
        raise RuntimeError(f"SerpApi 回傳錯誤: {data['error']}")

    results = []
    for d in data.get("destinations", []):
        price = d.get("flight_price")
        start_date = d.get("start_date")
        end_date = d.get("end_date")

        if not price or not start_date:
            continue
        if start_date > END_DATE_LIMIT:
            continue

        airport_info = d.get("destination_airport") or {}
        airport_code = airport_info.get("code", "") if isinstance(airport_info, dict) else ""

        results.append({
            "country_code": country_code,
            "country": country_info["name"],
            "city": d.get("name", "未知城市"),
            "airport_code": airport_code,
            "query_month": f"{year}-{month:02d}",
            "price": int(price),
            "start_date": start_date,
            "end_date": end_date or "",
            "trip_days": calc_days(start_date, end_date) if end_date else None,
            "airline": d.get("airline") or "未標示",
            "airline_code": d.get("airline_code") or "",
            "duration_min": d.get("flight_duration"),
            "stops": d.get("number_of_stops", 0),
            "thumbnail": d.get("thumbnail") or "",
            "link": d.get("link") or "https://www.google.com/travel/flights",
        })

    return results


def main():
    api_key = os.getenv("SERPAPI_KEY")
    if not api_key:
        raise EnvironmentError("找不到 SERPAPI_KEY 環境變數，請確認 GitHub Secrets 設定。")

    now = datetime.now(TAIPEI_TZ)
    prev_prices = load_previous_prices()

    # 決定本次要查詢哪些國家
    if TARGET_COUNTRIES_ENV == "ALL" or not TARGET_COUNTRIES_ENV:
        selected_codes = list(COUNTRIES.keys())
    else:
        selected_codes = [
            c.strip() for c in TARGET_COUNTRIES_ENV.split(",") if c.strip() in COUNTRIES
        ]
        if not selected_codes:
            selected_codes = list(COUNTRIES.keys())

    # 只查詢尚未過期的目標月份
    active_months = [
        (y, m) for (y, m) in TARGET_MONTHS
        if (y, m) >= (now.year, now.month)
    ]

    all_deals = []
    errors = []

    for c_code in selected_codes:
        c_info = COUNTRIES[c_code]
        for year, month in active_months:
            try:
                deals = fetch_country_month_deals(api_key, c_code, c_info, year, month)
                all_deals.extend(deals)
            except Exception as e:
                msg = f"[{c_info['name']}] {year}-{month:02d} 查詢失敗: {e}"
                print(f"[Error] {msg}")
                errors.append(msg)

    # 計算價差並依價格由低到高排序
    for item in all_deals:
        key = f"{item['country_code']}_{item['city']}_{item['query_month']}"
        prev = prev_prices.get(key)
        item["price_diff"] = (item["price"] - prev) if isinstance(prev, int) else 0

    all_deals.sort(key=lambda x: (x["price"], x["start_date"]))

    # 取得剩餘額度
    quota = get_account_quota(api_key)

    payload = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M"),
        "timezone": "UTC+8 (台灣時間)",
        "config": {
            "departure": DEPARTURE_AIRPORTS,
            "countries": [COUNTRIES[c]["name"] for c in selected_codes],
            "travel_duration": TRAVEL_DURATION,
            "stops": STOPS,
            "end_date_limit": END_DATE_LIMIT,
        },
        "quota": quota,
        "errors": errors,
        "flights": all_deals,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"完成！共寫入 {len(all_deals)} 筆機票資料至 {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
