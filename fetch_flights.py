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

DURATION_LABELS = {
    1: "週末短程",
    2: "約 1 週",
    3: "約 2 週",
}

# 可透過 GitHub Actions 手動觸發時調整
TARGET_COUNTRIES_ENV = os.getenv("TARGET_COUNTRIES", "ALL").strip().upper()
TARGET_DURATIONS_ENV = os.getenv("TARGET_DURATIONS", "1,2").strip()
MIN_TRIP_DAYS = int(os.getenv("MIN_TRIP_DAYS", "3"))  # 最低行程天數（含首尾日，3 = 3天2夜）
STOPS = int(os.getenv("STOPS", "1"))                  # 0=不限, 1=僅直飛, 2=1轉機以內


def get_account_quota(api_key: str) -> dict:
    """查詢 SerpApi 剩餘額度（官方 Account API，免費不扣次）"""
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
    """讀取上一次各「國家+城市+月份+行程類型」最低價，用來計算漲跌"""
    if not OUTPUT_PATH.exists():
        return {}
    try:
        old_data = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        prev_map = {}
        for item in old_data.get("flights", []):
            c_code = item.get("country_code", "JP")
            dur_type = item.get("duration_type", 2)
            key = f"{c_code}_{item.get('city')}_{item.get('query_month')}_{dur_type}"
            prev_map[key] = item.get("price")
        return prev_map
    except Exception:
        return {}


def calc_days(start_str: str, end_str: str):
    """計算行程總天數（含出發與回程日，例：1/8 去、1/10 回 = 3 天）"""
    try:
        d1 = datetime.strptime(start_str, "%Y-%m-%d")
        d2 = datetime.strptime(end_str, "%Y-%m-%d")
        return (d2 - d1).days + 1
    except Exception:
        return None


def fetch_country_month_deals(
    api_key: str,
    country_code: str,
    country_info: dict,
    year: int,
    month: int,
    travel_duration: int,
    today_str: str,
) -> list:
    params = {
        "engine": "google_travel_explore",
        "departure_id": DEPARTURE_AIRPORTS,
        "arrival_area_id": country_info["area_id"],
        "month": month,
        "travel_duration": travel_duration,
        "stops": STOPS,
        "currency": "TWD",
        "hl": "zh-tw",
        "gl": "tw",
        "api_key": api_key,
    }
    dur_label = DURATION_LABELS.get(travel_duration, f"類型{travel_duration}")
    print(f"正在查詢 [{country_info['name']}] {year}-{month:02d} ({dur_label}) 機票...")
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

        if not price or not start_date or not end_date:
            continue
        if start_date < today_str or start_date > END_DATE_LIMIT:
            continue

        trip_days = calc_days(start_date, end_date)
        if trip_days is None or trip_days < MIN_TRIP_DAYS:
            continue

        airport_info = d.get("destination_airport") or {}
        airport_code = airport_info.get("code", "") if isinstance(airport_info, dict) else ""

        results.append({
            "country_code": country_code,
            "country": country_info["name"],
            "city": d.get("name", "未知城市"),
            "airport_code": airport_code,
            "query_month": f"{year}-{month:02d}",
            "duration_type": travel_duration,
            "duration_label": dur_label,
            "price": int(price),
            "start_date": start_date,
            "end_date": end_date,
            "trip_days": trip_days,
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
    today_str = now.strftime("%Y-%m-%d")
    prev_prices = load_previous_prices()

    # 解析國家
    if TARGET_COUNTRIES_ENV == "ALL" or not TARGET_COUNTRIES_ENV:
        selected_codes = list(COUNTRIES.keys())
    else:
        selected_codes = [
            c.strip() for c in TARGET_COUNTRIES_ENV.split(",") if c.strip() in COUNTRIES
        ]
        if not selected_codes:
            selected_codes = list(COUNTRIES.keys())

    # 解析行程長度類型（1=週末短程, 2=約1週, 3=約2週）
    selected_durations = [
        int(x.strip()) for x in TARGET_DURATIONS_ENV.split(",")
        if x.strip() in {"1", "2", "3"}
    ]
    if not selected_durations:
        selected_durations = [1, 2]

    # 只查詢尚未過期的目標月份
    active_months = [
        (y, m) for (y, m) in TARGET_MONTHS
        if (y, m) >= (now.year, now.month)
    ]

    all_deals = []
    seen = set()
    errors = []

    for c_code in selected_codes:
        c_info = COUNTRIES[c_code]
        for year, month in active_months:
            for dur in selected_durations:
                try:
                    deals = fetch_country_month_deals(
                        api_key, c_code, c_info, year, month, dur, today_str
                    )
                    for item in deals:
                        # 若不同長度抓到完全相同的航班與價格則去重
                        dedup_key = (
                            item["country_code"],
                            item["city"],
                            item["airport_code"],
                            item["start_date"],
                            item["end_date"],
                            item["price"],
                        )
                        if dedup_key not in seen:
                            seen.add(dedup_key)
                            all_deals.append(item)
                except Exception as e:
                    msg = f"[{c_info['name']}] {year}-{month:02d} (duration={dur}) 查詢失敗: {e}"
                    print(f"[Error] {msg}")
                    errors.append(msg)

    # 計算價差並依價格由低到高排序
    for item in all_deals:
        key = f"{item['country_code']}_{item['city']}_{item['query_month']}_{item['duration_type']}"
        prev = prev_prices.get(key)
        item["price_diff"] = (item["price"] - prev) if isinstance(prev, int) else 0

    all_deals.sort(key=lambda x: (x["price"], x["start_date"]))

    quota = get_account_quota(api_key)

    payload = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M"),
        "timezone": "UTC+8 (台灣時間)",
        "config": {
            "departure": DEPARTURE_AIRPORTS,
            "countries": [COUNTRIES[c]["name"] for c in selected_codes],
            "travel_durations": selected_durations,
            "min_trip_days": MIN_TRIP_DAYS,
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
    print(f"完成！共寫入 {len(all_deals)} 筆 {MIN_TRIP_DAYS} 天以上機票資料至 {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
