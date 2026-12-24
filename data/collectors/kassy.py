"""Дополнение цен спектаклей Пермского ТЮЗа по афише Кассы Ру.

Источник: https://perm.kassy.ru/organizer/97-1433/
Цена связывается со спектаклем по нормализованному названию и дате показа.
Если совпадение неоднозначно или дата не совпадает, цена не подставляется.
"""
import re
import time
from datetime import date
from difflib import SequenceMatcher

import requests
from bs4 import BeautifulSoup

from processing import price_number

URL = "https://perm.kassy.ru/organizer/97-1433/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}
MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
DATE_RE = re.compile(r"(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+(\d{4})\s+(\d{1,2}):(\d{2})", re.I)
PRICE_RE = re.compile(
    r"Билеты\s+в\s+наличии\s*:\s*(\d[\d\s]*)\s*(?:[—–-]\s*(\d[\d\s]*))?\s*(?:₽|руб|)", re.I
)


def normalize_title(value):
    value = (value or "").lower().replace("ё", "е")
    value = re.sub(r"\([^)]*\)", " ", value)
    value = re.sub(r"[^а-яa-z0-9]+", " ", value)
    return " ".join(value.split())


def parse_date(value):
    match = DATE_RE.search(value or "")
    if not match:
        return None
    day, month, year, hour, minute = match.groups()
    try:
        return f"{int(year):04d}-{MONTHS[month.lower()]:02d}-{int(day):02d}T{int(hour):02d}:{int(minute):02d}"
    except ValueError:
        return None


def extract_cards(html):
    """Находит карточки по заголовкам и поднимается до ближайшего блока с датой и ценой."""
    soup = BeautifulSoup(html, "html.parser")
    result = []
    headings = soup.find_all(["h2", "h3"])
    for heading in headings:
        title = heading.get_text(" ", strip=True)
        if not title:
            continue
        node = heading
        card_text = ""
        for _ in range(8):
            node = node.parent if node else None
            if node is None:
                break
            text = node.get_text(" ", strip=True)
            if DATE_RE.search(text) and PRICE_RE.search(text):
                card_text = text
                break
        if not card_text:
            continue
        date_match = parse_date(card_text)
        price_match = PRICE_RE.search(card_text)
        if not date_match or not price_match:
            continue
        low = int(re.sub(r"\s", "", price_match.group(1)))
        high_raw = price_match.group(2)
        high = int(re.sub(r"\s", "", high_raw)) if high_raw else None
        if not (50 <= low <= 50000) or (high is not None and not (low <= high <= 50000)):
            continue
        price = f"{low} ₽" if high is None or high == low else f"{low}–{high} ₽"
        result.append({"title": title, "normalized": normalize_title(title), "start": date_match, "price": price})
    # Один и тот же блок может быть найден более одного раза из-за вложенных заголовков.
    unique = {}
    for item in result:
        unique[(item["normalized"], item["start"], item["price"])] = item
    return list(unique.values())


def fetch_prices():
    last_error = None
    for attempt in range(2):
        try:
            response = requests.get(URL, headers=HEADERS, timeout=(7, 18))
            response.raise_for_status()
            response.encoding = response.apparent_encoding
            cards = extract_cards(response.text)
            print(f"Кассы Ру: на странице найдено билетных карточек: {len(cards)}")
            return cards
        except requests.RequestException as error:
            last_error = error
            print(f"Кассы Ру: попытка {attempt + 1}/2 — {type(error).__name__}")
            if attempt == 0:
                time.sleep(2)
    raise last_error


def fill_theatre_prices(events):
    """Дополняет цены только у событий ТЮЗа; возвращает число обновлённых карточек."""
    theatre_events = [e for e in events if e.get("source") == "perm-tuz" and not e.get("price")]
    if not theatre_events:
        print("Кассы Ру: у ТЮЗа нет событий без цены")
        return 0
    try:
        ticket_events = fetch_prices()
    except requests.RequestException as error:
        print(f"Кассы Ру: не удалось получить афишу ({type(error).__name__}); цены ТЮЗа не дополнены")
        return 0

    updated = 0
    unmatched = 0
    for event in theatre_events:
        event_start = (event.get("start") or "")[:16]
        title = normalize_title(event.get("title"))
        candidates = [item for item in ticket_events if item["start"] == event_start]
        if not candidates:
            unmatched += 1
            continue
        scored = sorted(
            ((SequenceMatcher(None, title, item["normalized"]).ratio(), item) for item in candidates),
            key=lambda pair: pair[0], reverse=True
        )
        score, match = scored[0]
        # Строгое сопоставление защищает от случайной цены другого спектакля.
        if score < 0.82 or (len(scored) > 1 and score - scored[1][0] < 0.04):
            unmatched += 1
            continue
        event["price"] = match["price"]
        event["price_min"] = price_number(match["price"])
        updated += 1

    print(f"Кассы Ру: найдено цен для ТЮЗа {updated} из {len(theatre_events)} событий без цены; без совпадения: {unmatched}")
    return updated
