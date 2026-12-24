"""Единый формат события, категории, фильтры, дубли, сортировка. Настройки лежат в rules.py"""
import html
import re
from datetime import datetime, timezone, timedelta

import rules

PERM_TZ = timezone(timedelta(hours=5))


def clean_text(s):
    return html.unescape(s or "").strip()


def split_raw(raw_category):
    return [r.strip().lower() for r in (raw_category or "").split(",") if r.strip()]


def categorize(title, raw_category=""):
    t = title.lower()
    for word, cat in rules.TITLE_OVERRIDES.items():          # 1. ручные правила
        if word in t:
            return cat
    for raw in split_raw(raw_category):                      # 2. категории источника
        if raw in rules.SOURCE_CATEGORY_MAP:
            return rules.SOURCE_CATEGORY_MAP[raw]
    text = f"{t} {(raw_category or '').lower()}"             # 3. слова-подсказки
    for cat, words in rules.KEYWORDS.items():
        if any(w in text for w in words):
            return cat
    return "Другое"


def price_number(price):
    """'от 500 ₽' -> 500, 'Бесплатно' -> 0, пусто/непонятно -> None. Нужно для фильтра по цене."""
    text = (price or "").lower()
    if "бесплат" in text:
        return 0
    m = re.search(r"\d[\d\s]*", text)
    return int(re.sub(r"\s", "", m.group(0))) if m else None


def make_event(title, start, url, source, place="", raw_category="", description="", image="",
               venue="", address="", price="", times=None):
    """Единый формат события. start - datetime в пермском времени.
    venue - название театра/площадки/организатора, address - адрес, price - строка цены ("от 500 ₽"),
    times - список всех дат и времён показа (datetime), start - ближайший из них."""
    all_times = sorted(set(times or [])) or ([start] if start else [])
    title = clean_text(title)
    return {
        "title": title,
        "category": categorize(title, raw_category),
        "raw_category": raw_category,
        "start": start.strftime("%Y-%m-%dT%H:%M") if start else "",
        "place": clean_text(place),
        "venue": clean_text(venue),
        "address": clean_text(address),
        "price": clean_text(price),
        "price_min": price_number(price),
        "times": [t.strftime("%Y-%m-%dT%H:%M") for t in all_times],
        "description": clean_text(description)[:250],
        "image": image or "",
        "url": url or "",
        "source": source,
    }


def reject_reason(ev):
    """Почему событие не попадает на сайт (None - попадает)."""
    # Каталоги постоянных развлечений (например, квесты) могут не иметь даты сеанса.
    untimed_source = ev.get("source") == "topkvestov"
    if not ev["title"] or (not ev["start"] and not untimed_source) or not ev["url"]:
        return "нет названия, даты или ссылки"
    if ev.get("start") and ev["start"][:10] < datetime.now(PERM_TZ).strftime("%Y-%m-%d"):
        return "уже прошло"
    if ev["url"] in rules.HIDE_URLS:
        return "скрыто по ссылке"
    title = ev["title"].lower()
    if any(w in title for w in rules.EXCLUDE_WORDS):
        return "слово в названии (EXCLUDE_WORDS)"
    if any(r in rules.EXCLUDE_SOURCE_CATEGORIES for r in split_raw(ev["raw_category"])):
        return "категория источника скрыта"
    place = ev["place"].lower()
    if any(p in place for p in rules.EXCLUDE_PLACES):
        return "место скрыто (EXCLUDE_PLACES)"
    if ev["category"] not in rules.SHOW_CATEGORIES:
        return "категория не включена в SHOW_CATEGORIES"
    return None


def _norm_key(value):
    value = (value or "").lower().replace("ё", "е")
    return " ".join(re.sub(r"[^а-яa-z0-9]+", " ", value).split())


def deduplicate(events):
    """Объединяет показы одного события по названию и площадке, сохраняя данные каждого сеанса."""
    grouped = {}
    result = []
    for ev in events:
        if not ev.get("start"):
            # Постоянные развлечения без даты (например, квесты) остаются отдельными карточками.
            key = ("untimed", _norm_key(ev.get("title")), _norm_key(ev.get("address") or ev.get("venue") or ev.get("source")))
        else:
            venue_key = _norm_key(ev.get("address") or ev.get("venue") or ev.get("place") or ev.get("source"))
            key = ("timed", _norm_key(ev.get("title")), venue_key)
        if key not in grouped:
            item = dict(ev)
            if ev.get("start"):
                dates = ev.get("times") or [ev["start"]]
                item["shows"] = []
                for dt in dates:
                    item["shows"].append({
                        "start": dt, "price": ev.get("price", ""),
                        "price_min": ev.get("price_min"),
                        "ticket_url": ev.get("ticket_url") or ev.get("url", ""),
                        "url": ev.get("url", "")
                    })
                item["shows"] = list({x["start"]: x for x in item["shows"]}.values())
                item["times"] = sorted(x["start"] for x in item["shows"])
                item["start"] = item["times"][0]
            grouped[key] = item
            result.append(item)
        else:
            item = grouped[key]
            if ev.get("start"):
                dates = ev.get("times") or [ev["start"]]
                for dt in dates:
                    show = {"start": dt, "price": ev.get("price", ""),
                            "price_min": ev.get("price_min"),
                            "ticket_url": ev.get("ticket_url") or ev.get("url", ""),
                            "url": ev.get("url", "")}
                    existing = next((x for x in item["shows"] if x["start"] == dt), None)
                    if existing is None:
                        item["shows"].append(show)
                    elif not existing.get("price") and show.get("price"):
                        existing.update(show)
                item["shows"].sort(key=lambda x: x["start"])
                item["times"] = [x["start"] for x in item["shows"]]
                item["start"] = item["times"][0]
            # Дополняем недостающие поля из другого источника, не затирая уже найденные.
            for field in ("image", "description", "address", "venue", "price", "ticket_url"):
                if not item.get(field) and ev.get(field):
                    item[field] = ev[field]
    return result


def process(events):
    """Фильтр -> без дублей -> сортировка по дате."""
    events = [e for e in events if reject_reason(e) is None]
    events = deduplicate(events)
    return sorted(events, key=lambda e: e["start"])