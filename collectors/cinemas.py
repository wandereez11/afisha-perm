"""Сбор киносеансов Перми: Мягкий кинотеатр СпешиLove и Киномакс.

Этот модуль не использует сторонние API постеров. Сначала пробуем официальную афишу
Мягкого кинотеатра, затем виджет расписания Киномакс. Структура страниц может
меняться, поэтому парсер терпимо относится к разметке и сообщает статистику.
"""
import json
import os
import re
import time
from datetime import datetime, date, timedelta
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup

from processing import make_event, PERM_TZ

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}

SOFT_BASE = "https://xn--80afglaffcnql0axc7p.xn--p1ai"
SOFT_AFFISHA = SOFT_BASE + "/prm/afisha"
SOFT_VENUE = "Мягкий кинотеатр СпешиLove"
SOFT_ADDRESS = "Пермь, ул. Спешилова, 114, ТРК СпешиLove"

KINOMAX_WIDGET = "https://widget.premieralight.ru/cinema/43?widgetKey=bc7cf027-cd4c-11eb-8fed-002590c33f38"
KINOMAX_VENUE = "Киномакс-Пермь"
KINOMAX_ADDRESS = "Пермь, ул. Мира, 41/1, ТРК Столица"

TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
TIME_PRICE_RE = re.compile(
    r"(?P<time>(?:[01]?\d|2[0-3]):[0-5]\d)\s*(?:Цена\s*:\s*)?(?P<price>\d{2,5}(?:\s*[-–]\s*\d{2,5})?)\s*(?:₽|руб(?:\.|лей)?)?",
    re.I,
)
DATE_RE = re.compile(r"(?P<day>\d{1,2})\.(?P<month>\d{1,2})(?:\.(?P<year>\d{4}))?")
GENRES = {
    "комедия", "драма", "триллер", "ужасы", "мультфильм", "анимация", "приключения",
    "семейный", "семейная", "семейное", "фантастика", "фэнтези", "боевик", "мелодрама",
    "детектив", "криминал", "биография", "военный", "документальный", "музыка", "вестерн",
}


def _text(node):
    return re.sub(r"\s+", " ", " ".join(node.stripped_strings).replace("\xa0", " ")).strip()


def _fetch(session, url):
    response = session.get(url, headers=HEADERS, timeout=(8, 25))
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return response.text


def _image_url(soup, card=None, base=SOFT_BASE):
    """Ищет постер в конкретной карточке: lazy-атрибуты, srcset, picture и CSS."""
    scope = card if card is not None else soup
    candidates = []
    bad = ("logo", "icon", "avatar", "sprite", "placeholder", "no-image", "no_image", "blank", "pixel", "loader")

    def add(value, score=0):
        if not value:
            return
        value = str(value).strip().strip('"\'')
        if not value or value.startswith(("data:", "blob:", "javascript:")):
            return
        full = urljoin(base, value)
        if not full.startswith(("https://", "http://")):
            return
        low = full.lower()
        if any(x in low for x in bad):
            return
        candidates.append((score, full))

    # Сначала метаданные самой страницы фильма (только когда ищем по всей странице).
    if card is None:
        for selector in ('meta[property="og:image"]', 'meta[name="twitter:image"]', 'meta[property="og:image:secure_url"]'):
            meta = soup.select_one(selector)
            if meta:
                add(meta.get('content'), 50000)

    for img in scope.select('img, source'):
        alt = (img.get('alt') or img.get('title') or '').lower()
        quality = 10000 if any(k in alt for k in ('постер', 'афиша', 'poster')) else 0
        for attr in ('data-original', 'data-src', 'data-lazy-src', 'data-image', 'data-img', 'src'):
            add(img.get(attr), quality + (1000 if attr != 'src' else 0))
        for attr in ('srcset', 'data-srcset'):
            for part in (img.get(attr) or '').split(','):
                bits = part.strip().split()
                if bits:
                    width = int(bits[1][:-1]) if len(bits) > 1 and bits[1].endswith('w') and bits[1][:-1].isdigit() else 0
                    add(bits[0], quality + width)

    # Некоторые афиши задают постер фоном элемента, а не через img.
    for node in scope.select('[style*="background"]'):
        style = node.get('style') or ''
        for value in re.findall(r'url\([\"\']?(.*?)[\"\']?\)', style, re.I):
            add(value, 500)

    # Не берём глобальный og:image страницы расписания: это часто логотип кинотеатра.
    if not candidates and card is None:
        for img in soup.select('img'):
            add(img.get('data-src') or img.get('src'), 0)

    return max(candidates, default=(0, ''))[1]


def _parse_date_label(text, today):
    match = DATE_RE.search(text or "")
    if not match:
        return None
    day, month = int(match.group("day")), int(match.group("month"))
    year = int(match.group("year") or today.year)
    try:
        value = date(year, month, day)
        if not match.group("year") and value < today - timedelta(days=30):
            value = date(year + 1, month, day)
        return value
    except ValueError:
        return None


def _soft_film_links(soup):
    found = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if re.search(r"/(?:prm/afisha/)?film/[^/?#]+", href):
            full = urljoin(SOFT_BASE, href)
            if full not in found:
                found.append(full)
    return found


def _soft_parse_film(session, url, today, days):
    html = _fetch(session, url)
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    title = _text(h1) if h1 else ""
    if not title:
        og = soup.find("meta", attrs={"property": "og:title"})
        title = (og.get("content") or "").split(" — ")[0].strip() if og else ""
    if not title or title.casefold() in GENRES:
        return []
    poster = _image_url(soup, base=SOFT_BASE)
    body_text = _text(soup)
    # Дата обычно стоит отдельным заголовком: «Сегодня 23.12», «Завтра 24.12».
    date_matches = list(DATE_RE.finditer(body_text))
    if not date_matches:
        return []
    events = []
    for i, date_match in enumerate(date_matches):
        show_date = _parse_date_label(date_match.group(0), today)
        if not show_date or not (today <= show_date <= today + timedelta(days=days - 1)):
            continue
        segment_start = date_match.end()
        segment_end = date_matches[i + 1].start() if i + 1 < len(date_matches) else len(body_text)
        segment = body_text[segment_start:segment_end]
        for match in TIME_PRICE_RE.finditer(segment):
            hour, minute = map(int, match.group("time").split(":"))
            start = datetime(show_date.year, show_date.month, show_date.day, hour, minute)
            price_raw = re.sub(r"\s", "", match.group("price"))
            price = f"от {price_raw} ₽" if "-" not in price_raw and "–" not in price_raw else f"{price_raw} ₽"
            events.append(make_event(
                title=title, start=start, url=url, source="soft-cinema",
                place=SOFT_VENUE, venue=SOFT_VENUE, address=SOFT_ADDRESS,
                raw_category="кино", description="Сеанс в Мягком кинотеатре СпешиLove",
                image=poster, price=price, times=[start],
            ))
    return events


def collect_soft_cinema(session, today, days):
    html = _fetch(session, SOFT_AFFISHA)
    soup = BeautifulSoup(html, "html.parser")
    links = _soft_film_links(soup)
    # Иногда афиша содержит ссылки без /prm/afisha, пробуем обычный /film/ URL.
    events = []
    errors = 0
    for url in links[:100]:
        try:
            events.extend(_soft_parse_film(session, url, today, days))
        except requests.RequestException:
            errors += 1
        time.sleep(0.08)
    return events, len(links), errors


def _kinomax_card_nodes(soup):
    cards = []
    selectors = "h1, h2, h3, h4, [class*='film'], [class*='movie'], [class*='title']"
    for heading in soup.select(selectors):
        title = _text(heading)
        if not title or title.lower() in {"киномакс-пермь", "сеансы на сегодня", "расписание"}:
            continue
        if len(title) > 160 or title.casefold() in GENRES:
            continue
        node = heading
        for _ in range(6):
            if not node.parent or node.parent.name in ("body", "html"):
                break
            node = node.parent
            txt = _text(node)
            if TIME_RE.search(txt) and len(txt) < 8000:
                cards.append((heading, node))
                break
    # Keep smallest unique blocks, but avoid duplicating a heading's parent.
    unique = {}
    for heading, card in cards:
        unique[id(card)] = (heading, card)
    result = list(unique.values())
    compact = []
    for item in result:
        card = item[1]
        if any(card is not other[1] and card in other[1].parents for other in result):
            continue
        compact.append(item)
    return compact


def _kinomax_date_pages(soup, today, days):
    """Ищет реальные ссылки календаря; если сайт не отдаёт их в HTML — только текущая дата."""
    found = {today: KINOMAX_WIDGET}
    candidates = list(soup.select("a[href]")) + list(soup.select("[data-date]"))
    for node in candidates:
        href = node.get("href") or ""
        raw_date = node.get("data-date") or ""
        label = _text(node)
        match = re.search(r"(20\d{2}-\d{2}-\d{2})", href + " " + raw_date)
        if match:
            try:
                d = date.fromisoformat(match.group(1))
            except ValueError:
                continue
        else:
            d = _parse_date_label(label, today)
        if not d or not (today <= d <= today + timedelta(days=days - 1)):
            continue
        if href and not href.startswith("#"):
            absolute = urljoin(KINOMAX_WIDGET, href)
            if "widgetKey=" not in absolute:
                separator = "&" if "?" in absolute else "?"
                absolute += separator + "widgetKey=bc7cf027-cd4c-11eb-8fed-002590c33f38"
            found[d] = absolute
        elif raw_date:
            found[d] = KINOMAX_WIDGET + "&date=" + raw_date
    return found


def collect_kinomax(session, today, days):
    first_html = _fetch(session, KINOMAX_WIDGET)
    first_soup = BeautifulSoup(first_html, "html.parser")
    date_pages = _kinomax_date_pages(first_soup, today, days)
    events = []
    total_cards = 0
    for show_date, page_url in date_pages.items():
        if page_url == KINOMAX_WIDGET:
            soup = first_soup
        else:
            try:
                soup = BeautifulSoup(_fetch(session, page_url), "html.parser")
            except requests.RequestException:
                continue
        cards = _kinomax_card_nodes(soup)
        total_cards += len(cards)
        # Если календарь не содержит ссылок на другие даты, не придумываем расписание:
        # используем только сегодняшнюю дату, которую реально вернул виджет.
        for heading, card in cards:
            title = _text(heading)
            title = re.sub(r"\s*(?:0|6|12|16|18)\+\s*$", "", title).strip()
            text = _text(card)
            # Удаляем заголовок из общего текста, чтобы не спутать его с жанром.
            text = text.replace(title, " ", 1)
            poster = _image_url(soup, card=card, base="https://widget.premieralight.ru")
            for match in TIME_PRICE_RE.finditer(text):
                hour, minute = map(int, match.group("time").split(":"))
                start = datetime(show_date.year, show_date.month, show_date.day, hour, minute)
                price_raw = re.sub(r"\s", "", match.group("price"))
                price = f"от {price_raw} ₽" if "-" not in price_raw and "–" not in price_raw else f"{price_raw} ₽"
                # Ссылку на покупку стараемся взять у конкретного сеанса.
                ticket_url = ""
                for a in card.find_all("a", href=True):
                    href = a["href"]
                    if any(k in href.lower() for k in ("ticket", "order", "session", "buy")):
                        ticket_url = urljoin("https://widget.premieralight.ru", href)
                        break
                event = make_event(
                    title=title, start=start, url=KINOMAX_WIDGET, source="kinomax",
                    place=KINOMAX_VENUE, venue=KINOMAX_VENUE, address=KINOMAX_ADDRESS,
                    raw_category="кино", description="Сеанс в кинотеатре Киномакс",
                    image=poster, price=price, times=[start],
                )
                event["ticket_url"] = ticket_url or KINOMAX_WIDGET
                events.append(event)
    return events, total_cards



# Резервный источник: Яндекс Афиша. На официальных страницах кинотеатров
# расписание иногда подгружается JavaScript, а requests получает пустую оболочку.
YANDEX_CINEMAS = {
    "Мягкий кинотеатр": {
        "url": "https://afisha.yandex.ru/perm/cinema/places/miagkii-kinoteatr-speshi-love",
        "source": "soft-cinema", "venue": SOFT_VENUE, "address": SOFT_ADDRESS,
    },
    "Киномакс": {
        "url": "https://afisha.yandex.ru/perm/cinema/places/kinomax-perm",
        "source": "kinomax", "venue": KINOMAX_VENUE, "address": KINOMAX_ADDRESS,
    },
}


def _yandex_price(text):
    m = re.search(r"(?:от\s*)?(\d[\d\s]*)\s*₽", text or "", re.I)
    if not m:
        return ""
    value = re.sub(r"\s+", "", m.group(1))
    return f"от {value} ₽"


def _collect_yandex_one(session, today, days, info):
    """Разбирает SSR-расписание Яндекс Афиши: заголовок фильма -> сеансы/цены."""
    url = info["url"]
    html = _fetch(session, url)
    soup = BeautifulSoup(html, "html.parser")
    events = []
    seen = set()
    headings = soup.select("h2, h3, h4")
    for heading in headings:
        title = _text(heading)
        if not title or title.casefold() in GENRES or len(title) > 140:
            continue
        # Не принимаем заголовки страницы/разделов за названия фильмов.
        if any(x in title.casefold() for x in ("расписание", "о кинотеатре", "киномакс", "мягкий кинотеатр")):
            continue
        card = None
        node = heading
        for _ in range(9):
            if not node.parent:
                break
            node = node.parent
            txt = _text(node)
            if TIME_RE.search(txt):
                hcount = len(node.select("h2, h3, h4"))
                if hcount <= 1:
                    card = node
                    break
            if node.name in ("main", "body", "html"):
                break
        if card is None:
            continue
        card_text = _text(card)
        times = list(TIME_RE.finditer(card_text))
        if not times:
            continue
        # Постер берём только из найденной карточки, чтобы не подставлять логотип.
        poster = _image_url(soup, card=card, base="https://afisha.yandex.ru")
        film_url = url
        a = heading.find_parent("a", href=True) or heading.find("a", href=True)
        if a:
            film_url = urljoin("https://afisha.yandex.ru", a.get("href", ""))
        for i, tm in enumerate(times):
            clock = tm.group(0)
            segment_end = times[i + 1].start() if i + 1 < len(times) else len(card_text)
            segment = card_text[tm.end():segment_end]
            price = _yandex_price(segment)
            hour, minute = map(int, clock.split(":"))
            start = datetime(today.year, today.month, today.day, hour, minute)
            key = (title.casefold(), clock)
            if key in seen:
                continue
            seen.add(key)
            ev = make_event(
                title=title, start=start, url=film_url, source=info["source"],
                place=info["venue"], venue=info["venue"], address=info["address"],
                raw_category="кино", description=f"Сеанс: {info['venue']}",
                image=poster, price=price, times=[start],
            )
            ev["ticket_url"] = url
            events.append(ev)
    return events, len(headings)


def _collect_yandex_fallback(session, today, days, source_name):
    info = YANDEX_CINEMAS[source_name]
    events, headings = _collect_yandex_one(session, today, days, info)
    print(f"{source_name} / Яндекс Афиша: заголовков {headings}, сеансов {len(events)}")
    return events

def collect(days=7):
    today = datetime.now(PERM_TZ).date()
    session = requests.Session()
    session.headers.update(HEADERS)
    all_events = []
    source_stats = {}

    # Сначала пробуем собственные источники кинотеатров.
    try:
        soft_events, links, errors = collect_soft_cinema(session, today, days)
        all_events.extend(soft_events)
        source_stats["Мягкий кинотеатр"] = (len(soft_events), f"официальная афиша: страниц фильмов {links}, ошибок страниц {errors}")
    except Exception as exc:
        source_stats["Мягкий кинотеатр"] = (0, f"официальная афиша: {type(exc).__name__}: {exc}")

    try:
        kinomax_events, cards = collect_kinomax(session, today, days)
        all_events.extend(kinomax_events)
        source_stats["Киномакс"] = (len(kinomax_events), f"виджет: карточек фильмов {cards}")
    except Exception as exc:
        source_stats["Киномакс"] = (0, f"виджет: {type(exc).__name__}: {exc}")

    # Если официальные страницы вернули пустую разметку — используем SSR-афишу Яндекса.
    if not any(e.get("source") == "soft-cinema" for e in all_events):
        try:
            all_events.extend(_collect_yandex_fallback(session, today, days, "Мягкий кинотеатр"))
        except Exception as exc:
            print(f"Мягкий кинотеатр / Яндекс Афиша: ошибка {type(exc).__name__}: {exc}")
    if not any(e.get("source") == "kinomax" for e in all_events):
        try:
            all_events.extend(_collect_yandex_fallback(session, today, days, "Киномакс"))
        except Exception as exc:
            print(f"Киномакс / Яндекс Афиша: ошибка {type(exc).__name__}: {exc}")

    # Убираем дубли одного сеанса.
    unique = {}
    for event in all_events:
        key = (event.get("source"), event.get("title", "").casefold(), event.get("venue"), event.get("start"))
        unique[key] = event

    for name, (count, details) in source_stats.items():
        print(f"{name}: сеансов {count}; {details}")
    result = list(unique.values())
    if not result:
        raise RuntimeError("официальные источники и резервная Яндекс Афиша не вернули сеансов")
    print("Кино: всего получено сеансов:", len(result))
    return result
