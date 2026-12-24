"""Получение цен спектаклей «Туки-Луки» по официальным ссылкам на Qtickets.

Сначала читаем афишу самого театра, затем для каждого показа открываем именно
его кнопку «Купить билет». Это позволяет не перепутать площадки и даты.
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from processing import price_number
from collectors import site_parser

URL = "https://tuki-luki.ru/afisha"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}
PAUSE = 0.2

# Цена в Qtickets обычно выглядит как «Купить от 800 руб.».
PRICE_PATTERNS = [
    re.compile(r"(?:купить\s*)?от\s*([\d\s\u00a0]+)\s*(?:₽|руб\.?|р\.)", re.I),
    re.compile(r"([\d\s\u00a0]+)\s*[–—-]\s*([\d\s\u00a0]+)\s*(?:₽|руб\.?|р\.)", re.I),
    re.compile(r"(?:цена|стоимость|билет\w*)[^\d]{0,35}([\d\s\u00a0]+)\s*(?:₽|руб\.?|р\.)", re.I),
]


def normalize_title(value):
    value = (value or "").lower().replace("ё", "е")
    value = re.sub(r"\b\d+\s*\+\b", " ", value)
    value = re.sub(r"[^а-яa-z0-9]+", " ", value)
    return " ".join(value.split())


def extract_price(html):
    soup = BeautifulSoup(html, "html.parser")
    # Сначала смотрим видимый текст, не используем произвольные числа со страницы.
    text = soup.get_text(" ", strip=True)
    for pattern in PRICE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        nums = [int(re.sub(r"\s|\u00a0", "", x)) for x in match.groups() if x]
        nums = [n for n in nums if 50 <= n <= 50000]
        if not nums:
            continue
        if len(nums) == 2:
            return f"{min(nums)}–{max(nums)} ₽"
        return f"от {nums[0]} ₽"
    return ""


def fetch_official_shows(session):
    response = session.get(URL, timeout=(7, 18))
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    soup = BeautifulSoup(response.text, "html.parser")
    shows = []
    # Селекторы Tilda официальной афиши; при изменении дизайна будет безопасный пропуск.
    for card in soup.select(".t-card__col"):
        title_el = card.select_one(".t-card__title")
        date_el = card.select_one(".t-card__uptitle")
        if not title_el or not date_el:
            continue
        title = title_el.get_text(" ", strip=True)
        date_text = date_el.get_text(" ", strip=True)
        times = site_parser.parse_all_times(date_text)
        if not title or not times:
            continue
        ticket_links = []
        for link in card.find_all("a", href=True):
            href = urljoin(URL, link["href"])
            if "qtickets" in href.lower():
                ticket_links.append(href)
        if not ticket_links:
            continue
        # Один билетный URL может относиться ко всем датам одного события.
        shows.append({
            "title": title,
            "normalized": normalize_title(title),
            "starts": {t.strftime("%Y-%m-%dT%H:%M") for t in times},
            "ticket_url": ticket_links[0],
            "card_text": card.get_text(" ", strip=True).lower(),
        })
    return shows


def fill_prices(events):
    target = [e for e in events if e.get("source") == "tuki-luki" and not e.get("price")]
    if not target:
        print("Туки-Луки / Qtickets: событий без цены нет")
        return 0

    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        shows = fetch_official_shows(session)
    except requests.RequestException as error:
        print(f"Туки-Луки / Qtickets: не удалось открыть официальную афишу ({type(error).__name__})")
        return 0

    print(f"Туки-Луки / Qtickets: на официальной афише найдено ссылок с датами: {len(shows)}")
    # Сопоставляем события с официальной афишей до сетевых запросов.
    assignments = []
    unmatched = 0
    matched = 0
    for event in target:
        event_title = normalize_title(event.get("title"))
        event_start = (event.get("start") or "")[:16]
        candidates = [s for s in shows if event_start in s["starts"] and
                      (event_title == s["normalized"] or
                       event_title in s["normalized"] or s["normalized"] in event_title)]
        if not candidates:
            unmatched += 1
            continue
        exact = [s for s in candidates if event_title == s["normalized"]]
        if len(exact) == 1:
            chosen = exact[0]
        elif len(candidates) == 1:
            chosen = candidates[0]
        else:
            unmatched += 1
            continue
        assignments.append((event, chosen["ticket_url"]))
        matched += 1

    # Загружаем разные билетные страницы параллельно, чтобы 14 событий не ждали друг друга.
    unique_urls = list(dict.fromkeys(url for _, url in assignments))
    def fetch_ticket_price(ticket_url):
        try:
            page = requests.get(ticket_url, headers=HEADERS, timeout=(6, 12))
            page.raise_for_status()
            page.encoding = page.apparent_encoding
            return ticket_url, extract_price(page.text), None
        except requests.RequestException as error:
            return ticket_url, "", type(error).__name__

    failed_pages = 0
    price_by_url = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch_ticket_price, url) for url in unique_urls]
        for future in as_completed(futures):
            ticket_url, price, error_name = future.result()
            price_by_url[ticket_url] = price
            if error_name:
                failed_pages += 1
                print(f"    Qtickets: не удалось открыть билетную страницу ({error_name})")

    updated = 0
    for event, ticket_url in assignments:
        price = price_by_url.get(ticket_url, "")
        if price:
            event["price"] = price
            event["price_min"] = price_number(price)
            event["ticket_url"] = ticket_url
            updated += 1
        else:
            unmatched += 1

    print(f"Туки-Луки / Qtickets: совпало событий {matched}/{len(target)}, найдено цен {updated}, не удалось открыть страниц: {failed_pages}, без совпадения/цены: {unmatched}")
    return updated
