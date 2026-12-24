"""Источник 1: API Timepad. Запрос -> JSON -> единый формат."""
from datetime import datetime
import requests
import time
from processing import make_event, PERM_TZ


def _get(token, params, attempts=3):
    """Запрос к API с повторами: при VPN/прокси соединение с Timepad иногда обрывается по таймауту."""
    for i in range(attempts):
        try:
            resp = requests.get("https://api.timepad.ru/v1/events",
                                headers={"Authorization": f"Bearer {token}"},
                                params=params, timeout=(8, 25))
            resp.raise_for_status()
            return resp
        except (requests.Timeout, requests.ConnectionError) as e:
            print(f"    Timepad: попытка {i + 1}/{attempts} не удалась ({type(e).__name__})")
            if i == attempts - 1:
                raise
            time.sleep(2 * (i + 1))


def fetch_raw(token, city, page=100, max_events=500):
    """Забираем события страницами: limit - размер страницы, skip - сколько пропустить."""
    events, skip = [], 0
    today = datetime.now().strftime("%Y-%m-%d")
    while True:
        resp = _get(token, {"cities": city, "limit": page, "skip": skip, "sort": "+starts_at",
                            "starts_at_min": today, "fields": "location,description_short,categories,organization,ticket_types"})
        data = resp.json()
        batch = data["values"]
        events += batch
        skip += page
        if not batch or skip >= data["total"] or len(events) >= max_events:
            break
    return events


def _price(raw):
    """Цена из типов билетов: 'Бесплатно', '500 ₽' или 'от 300 ₽'."""
    prices = [t.get("price") for t in (raw.get("ticket_types") or []) if t.get("price") is not None]
    if not prices:
        return ""
    low = min(prices)
    if max(prices) == 0:
        return "Бесплатно"
    return f"{low:g} ₽" if low == max(prices) else f"от {low:g} ₽"


def to_event(raw):
    start = datetime.strptime(raw["starts_at"], "%Y-%m-%dT%H:%M:%S%z").astimezone(PERM_TZ)
    loc = raw.get("location") or {}
    cats = ", ".join(c.get("name", "") for c in (raw.get("categories") or []))
    poster = (raw.get("poster_image") or {}).get("default_url") or ""
    if poster.startswith("//"):
        poster = "https:" + poster
    return make_event(
        title=raw.get("name", ""), start=start, url=raw.get("url", ""), source="timepad",
        place=loc.get("address") or loc.get("city") or "", raw_category=cats,
        description=raw.get("description_short") or "", image=poster,
        venue=(raw.get("organization") or {}).get("name", ""), address=loc.get("address") or "",
        price=_price(raw),
    )


def collect(token, city="Пермь", max_events=500):
    return [to_event(r) for r in fetch_raw(token, city, max_events=max_events)]