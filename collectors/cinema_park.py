"""Расписание кинотеатров Синема Парк в Перми.

Собирает сеансы на ближайшие дни с официальных страниц сети.
Один фильм на одной площадке объединяется в карточку, а отдельные сеансы
передаются в processing.deduplicate(), где сохраняются индивидуальные цены.
"""
import json
import re
import time
from datetime import datetime, date, timedelta
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from processing import make_event, PERM_TZ

BASE = "https://kinoteatr.ru"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}
CINEMAS = [
    {
        "slug": "semya", "name": "Синема Парк Семья",
        "address": "Пермь, ул. Революции, 13, ТРК Семья",
    },
    {
        "slug": "planeta", "name": "Синема Парк Планета",
        "address": "Пермь, шоссе Космонавтов, 162Б, ТРЦ Планета",
    },
]
TIME_PRICE_RE = re.compile(r"(?P<time>(?:[01]?\d|2[0-3]):[0-5]\d)\s*(?:от\s*)?(?P<price>\d[\d\s\u00a0]*)\s*(?:р\.?|руб(?:\.|лей)?)", re.I)
AGE_RE = re.compile(r"^\s*(?:Новинка\s*)?(?:0|6|12|16|18)\+\s*")
DURATION_RE = re.compile(r"\b\d+\s*ч\.?\s*\d*\s*мин\.?", re.I)
FILM_POSTER_CACHE = {}


def _text(node):
    return " ".join(node.stripped_strings).replace("\xa0", " ").strip()


def _clean_title(value):
    value = AGE_RE.sub("", value or "")
    value = re.sub(r"^(?:комедия|драма|триллер|ужасы|мультфильм|анимация|приключения|семейный|фантастика|фэнтези|боевик|мелодрама|историческая драма)(?:\s*[,/·-]\s*|\s+)+", "", value, flags=re.I)
    value = re.sub(r"\s+", " ", value).strip(" -|·")
    return value


def _candidate_cards(soup):
    """Находит минимальные блоки, в которых одновременно есть фильм и сеансы."""
    time_nodes = []
    for node in soup.find_all(True):
        if node.name in ("html", "body", "script", "style", "svg", "path"):
            continue
        txt = _text(node)
        if TIME_PRICE_RE.search(txt) and 12 < len(txt) < 12000:
            time_nodes.append(node)

    title_selector = "h1, h2, h3, h4, [class*='title'], [class*='name']"
    cards = []
    for time_node in time_nodes:
        candidate = time_node
        # Вёрстка часто разносит заголовок и сеансы по соседним элементам.
        # Поднимаемся вверх, пока не найдём ближайший общий контейнер.
        for _ in range(7):
            if candidate.select_one(title_selector):
                cards.append(candidate)
                break
            if not candidate.parent or candidate.parent.name in ("body", "html"):
                break
            candidate = candidate.parent

    # Убираем вложенные дубли: оставляем самый маленький контейнер с заголовком.
    unique = {id(x): x for x in cards}
    cards = list(unique.values())
    compact = []
    for node in cards:
        if any(node is not other and node in other.parents for other in cards):
            continue
        compact.append(node)

    # На некоторых страницах заголовок — обычная текстовая строка без h-тега.
    if not compact:
        for node in time_nodes:
            parent = node
            for _ in range(5):
                if not parent.parent or parent.parent.name in ("body", "html"):
                    break
                parent = parent.parent
            if len(_text(parent)) < 12000:
                compact.append(parent)
    return list({id(x): x for x in compact}.values())


def _title_from_card(card):
    for heading in card.select("h1, h2, h3, h4, [class*='title'], [class*='name']"):
        candidate = _clean_title(_text(heading))
        if 2 < len(candidate) < 180 and not TIME_PRICE_RE.fullmatch(candidate):
            return candidate
    text = _text(card)
    # Формат официальной афиши: возраст, жанр, название, дистрибьютор, длительность.
    text = TIME_PRICE_RE.sub(" ", text)
    text = DURATION_RE.sub(" ", text)
    text = re.sub(r"\b(?:2D|3D|IMAX|Screen ?Max|Стандарт|Премиум|Мувик|SUBS)\b", " ", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    text = AGE_RE.sub("", text)
    text = re.sub(r"^(?:комедия|драма|триллер|ужасы|мультфильм|анимация|приключения|семейный|фантастика|фэнтези|боевик|мелодрама|историческая драма)(?:\s*[,/·-]\s*|\s+)+", "", text, flags=re.I)
    # Убираем типичные служебные фрагменты после названия.
    text = re.split(r"\b(?:НМГ кинопрокат|Централ Партнершип|АТМОСФЕРА КИНО|Cinema Park Distribution|Каро Премьер|Вольга)\b", text, maxsplit=1, flags=re.I)[0]
    text = re.sub(r"\s+", " ", text).strip(" ,.;|-")
    return _clean_title(text[:180])



def _image_candidates(node):
    """Собирает изображения из img/source, включая lazy-load и srcset."""
    found = []
    for tag in node.select('img, source'):
        attrs = ('data-original', 'data-src', 'data-lazy-src', 'data-image',
                 'data-img', 'data-original-src', 'src')
        for attr in attrs:
            value = (tag.get(attr) or '').strip()
            if value and not value.startswith('data:'):
                found.append((value, 0, tag.get('width'), tag.get('height')))
        for attr in ('srcset', 'data-srcset'):
            srcset = tag.get(attr) or ''
            for item in srcset.split(','):
                bits = item.strip().split()
                if not bits:
                    continue
                size = 0
                if len(bits) > 1:
                    m = re.match(r'(\d+)(w|x)', bits[1])
                    if m:
                        size = int(m.group(1)) * (1000 if m.group(2) == 'x' else 1)
                found.append((bits[0], size, tag.get('width'), tag.get('height')))
    # Убираем одинаковые URL, сохраняя вариант с наибольшим заявленным размером.
    best = {}
    for url, size, width, height in found:
        old = best.get(url)
        if old is None or size > old[0]:
            best[url] = (size, width, height)
    return [(url, *meta) for url, meta in best.items()]


def _poster_score(url, size=0, width=None, height=None, source=''):
    lowered = url.lower()
    if any(word in lowered for word in ('logo', 'icon', 'avatar', 'sprite', 'placeholder', 'banner', 'loader')):
        return -100000
    if lowered.endswith(('.svg', '.gif', '.webp?format=icon')):
        return -100000
    score = int(size or 0)
    try:
        w, h = int(width or 0), int(height or 0)
        score += min(w * h, 4000000) // 10
        if w and h and (h / w) > 1.15:
            score += 5000  # вертикальный формат характерен для кинопостера
    except (TypeError, ValueError):
        pass
    if source == 'og:image':
        score += 20000
    if any(word in lowered for word in ('poster', 'film', 'movie', 'upload', 'media', 'preview')):
        score += 500
    # Формат постера обычно вертикальный; горизонтальные кадры галереи не должны
    # вытеснять постер, если у них не указано явное большое разрешение.
    if width and height:
        try:
            if int(height) > int(width) * 1.15:
                score += 12000
            elif int(width) > int(height) * 1.25:
                score -= 3000
        except (TypeError, ValueError):
            pass
    return score


def _poster_from_card(card):
    """Резерв: выбирает наиболее крупное изображение прямо из карточки расписания."""
    candidates = _image_candidates(card)
    ranked = []
    for url, size, width, height in candidates:
        full = urljoin(BASE, url)
        ranked.append((_poster_score(full, size, width, height), full))
    ranked = [item for item in ranked if item[0] > -100000]
    return max(ranked, default=(0, ''))[1]


def _film_page_from_card(card):
    """Ссылка на страницу фильма; на ней обычно лежит большой официальный постер."""
    for a in card.select('a[href]'):
        href = (a.get('href') or '').strip()
        if '/film/' in href.lower() or '/movie/' in href.lower():
            return urljoin(BASE, href)
    return ''


def _poster_from_film_page(session, film_url):
    """Загружает страницу фильма и выбирает самый качественный постер.

    Сначала проверяются OpenGraph/Twitter preview, затем изображения галереи
    и lazy-load атрибуты. Это позволяет брать большой файл со страницы фильма,
    а не маленькую миниатюру из расписания.
    """
    if not film_url:
        return ''
    try:
        response = session.get(film_url, timeout=(8, 20))
        response.raise_for_status()
        response.encoding = response.apparent_encoding
    except requests.RequestException:
        return ''

    soup = BeautifulSoup(response.text, 'html.parser')
    ranked = []
    for selector, source in (
        ('meta[property="og:image"]', 'og:image'),
        ('meta[name="twitter:image"]', 'twitter:image'),
        ('meta[property="og:image:secure_url"]', 'og:image'),
    ):
        for meta in soup.select(selector):
            value = (meta.get('content') or '').strip()
            if value:
                full = urljoin(film_url, value)
                ranked.append((_poster_score(full, source=source), full))

    # На странице фильма галерея содержит крупные изображения; выбираем
    # вариант с наибольшим заявленным размером/разрешением.
    for url, size, width, height in _image_candidates(soup):
        full = urljoin(film_url, url)
        ranked.append((_poster_score(full, size, width, height), full))

    ranked = [item for item in ranked if item[0] > -100000]
    if not ranked:
        return ''
    return max(ranked, key=lambda item: item[0])[1]


def parse_html(html, cinema, show_date, session=None):
    # Для страниц фильмов используем ту же сессию с User-Agent и заголовками,
    # что и для расписания: прямой requests.get без них часто отдаёт другую страницу.
    session = session or requests.Session()
    if not session.headers.get("User-Agent"):
        session.headers.update(HEADERS)
    soup = BeautifulSoup(html, "html.parser")
    results, seen = [], set()
    for card in _candidate_cards(soup):
        title = _title_from_card(card)
        if not title or len(title) > 180:
            continue
        matches = list(TIME_PRICE_RE.finditer(_text(card)))
        if not matches:
            continue
        ticket_url = ""
        film_url = _film_page_from_card(card)
        if film_url and film_url not in FILM_POSTER_CACHE:
            FILM_POSTER_CACHE[film_url] = _poster_from_film_page(session, film_url)
        # Большой постер со страницы фильма важнее миниатюры афиши.
        poster_url = FILM_POSTER_CACHE.get(film_url, '') or _poster_from_card(card)
        for a in card.find_all("a", href=True):
            href = a.get("href", "")
            if any(word in href.lower() for word in ("buy", "ticket", "widget", "session", "order")):
                ticket_url = urljoin(BASE, href)
                break
        page_url = f"{BASE}/raspisanie-kinoteatrov/perm/{cinema['slug']}/?date={show_date.isoformat()}"
        for match in matches:
            hour, minute = map(int, match.group("time").split(":"))
            price = int(re.sub(r"\s", "", match.group("price")))
            start = datetime(show_date.year, show_date.month, show_date.day, hour, minute)
            key = (title.casefold(), cinema["slug"], start.isoformat())
            if key in seen:
                continue
            seen.add(key)
            event = make_event(
                title=title, start=start, url=page_url, source="cinema-park",
                place=cinema["name"], venue=cinema["name"], address=cinema["address"],
                raw_category="кино", description="Сеанс в кинотеатре Синема Парк",
                image=poster_url, price=f"от {price} ₽", times=[start],
            )
            event["ticket_url"] = ticket_url or page_url
            results.append(event)
    return results


def collect(days=7):
    today = datetime.now(PERM_TZ).date()
    all_events, errors = [], []
    session = requests.Session()
    session.headers.update(HEADERS)
    for cinema in CINEMAS:
        for offset in range(days):
            show_date = today + timedelta(days=offset)
            url = f"{BASE}/raspisanie-kinoteatrov/perm/{cinema['slug']}/?date={show_date.isoformat()}"
            try:
                response = session.get(url, timeout=(8, 25))
                response.raise_for_status()
                response.encoding = response.apparent_encoding
                parsed = parse_html(response.text, cinema, show_date, session=session)
                all_events.extend(parsed)
                if not parsed:
                    # Запоминаем факт пустой разметки отдельно от сетевой ошибки.
                    errors.append(f"{cinema['name']} {show_date}: HTML {len(response.text)} символов, сеансы не распознаны")
            except requests.RequestException as exc:
                errors.append(f"{cinema['name']} {show_date}: {type(exc).__name__}")
            time.sleep(0.25)
    if not all_events:
        details = "; ".join(errors[:4])
        raise RuntimeError("официальные страницы не вернули распознанных сеансов" + (f"; диагностика: {details}" if details else ""))
    # Убираем повторные сеансы, сохраняя различающиеся цены/ссылки.
    unique = {}
    for event in all_events:
        key = (event["title"], event["venue"], event["start"])
        if key not in unique or (not unique[key].get("ticket_url") and event.get("ticket_url")):
            unique[key] = event
    return list(unique.values())
