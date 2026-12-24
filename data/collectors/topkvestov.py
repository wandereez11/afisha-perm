"""Парсер каталога квестов ТОП Квестов (Пермь).

Источник содержит постоянные развлечения, а не события с фиксированной датой.
Поэтому у таких карточек start/times пустые, а дополнительные параметры сохраняются
в duration, players, age, rating.
"""
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from processing import make_event

URL = "https://perm.topkvestov.ru/kvestyi"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

PRICE_RE = re.compile(r"(?:от\s*)?\d[\d\s]*\s*(?:₽|руб\.?|р\.)", re.I)
ADDRESS_RE = re.compile(r"(?:г\.?\s*Пермь,?\s*)?(?:ул\.?|улица|проспект|пр-т|шоссе|переулок)\s+[^,|]+(?:,\s*(?:д\.?\s*)?\d+[А-Яа-яA-Za-z\-/]*)?", re.I)
PLAYERS_RE = re.compile(r"(\d+)\s*[–—-]\s*(\d+)\s*(?:чел\.?|человек)", re.I)
DURATION_RE = re.compile(r"(\d+)\s*(?:мин\.?|минут)", re.I)
AGE_RE = re.compile(r"(\d{1,2})\s*\+")
RATING_RE = re.compile(r"(?<!\d)(\d[.,]\d)(?!\d)")


def fetch_html(url=URL):
    response = requests.get(url, headers=HEADERS, timeout=(6, 15))
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    return response.text


def _text(node):
    return " | ".join(node.stripped_strings).replace('\xa0', ' ')


def _card_for_link(link):
    """Выбирает компактный контейнер вокруг ссылки с названием квеста."""
    node = link
    best = link
    for _ in range(7):
        if node.parent is None:
            break
        node = node.parent
        txt = _text(node)
        if len(txt) > 1600:
            break
        # карточка обычно содержит цену и адрес; сохраняем самый маленький контейнер
        if PRICE_RE.search(txt) and (ADDRESS_RE.search(txt) or 'Пермь' in txt):
            best = node
            break
        best = node
    return best


def _clean_address(text):
    match = ADDRESS_RE.search(text)
    if not match:
        return ''
    address = match.group(0).strip(' ,')
    if not address.lower().startswith('г.') and not address.lower().startswith('г '):
        address = 'г. Пермь, ' + address
    return address


def _extract_image(card):
    img = card.find('img')
    if not img:
        return ''
    for attr in ('src', 'data-src', 'data-lazy-src'):
        val = img.get(attr)
        if val and not val.startswith('data:'):
            return urljoin(URL, val)
    return ''


def parse_html(html):
    soup = BeautifulSoup(html, 'html.parser')
    result, seen = [], set()
    # На странице название квеста находится в ссылке, часто внутри заголовка.
    links = soup.select('h2 a[href], h3 a[href], h4 a[href]')
    if not links:
        links = [a for a in soup.find_all('a', href=True) if len(_text(a)) >= 4]

    for link in links:
        title = _text(link)
        href = link.get('href', '')
        if not title or not href or title in ('Забронировать', 'Показать ещё'):
            continue
        # Слишком общие/служебные ссылки не являются квестами.
        if any(w in href.lower() for w in ('/map', '/reviews', '/login', '/contacts')):
            continue
        card = _card_for_link(link)
        text = _text(card)
        if title not in text:
            continue
        price_match = PRICE_RE.search(text)
        if not price_match:
            continue
        if (title, href) in seen:
            continue
        seen.add((title, href))

        price = price_match.group(0).replace('руб.', '₽').replace('руб', '₽').replace('р.', '₽')
        address = _clean_address(text)
        players = PLAYERS_RE.search(text)
        duration = DURATION_RE.search(text)
        age = AGE_RE.search(text)
        rating = RATING_RE.search(text)
        players_text = f"{players.group(1)}–{players.group(2)} чел." if players else ''
        duration_text = f"{duration.group(1)} мин." if duration else ''
        age_text = f"{age.group(1)}+" if age else ''
        rating_text = rating.group(1).replace(',', '.') if rating else ''

        event = make_event(
            title=title,
            start=None,
            url=urljoin(URL, href),
            source='topkvestov',
            place=address,
            raw_category='квест',
            description=text,
            image=_extract_image(card),
            venue='Квест',
            address=address,
            price=price,
            times=[]
        )
        event['duration'] = duration_text
        event['players'] = players_text
        event['age'] = age_text
        event['rating'] = rating_text
        result.append(event)
    return result


def collect():
    """Получает каталог; при сбое update.py использует кэш источника."""
    return parse_html(fetch_html())
