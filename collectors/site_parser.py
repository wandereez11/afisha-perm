"""Источник 2: парсер сайтов афиши (requests + BeautifulSoup).

Работает в двух режимах для каждого сайта:
  1) JSON-LD: многие сайты прячут события в скрипте <script type="application/ld+json"> (тип Event).
     Тогда ничего подбирать не нужно.
  2) CSS-селекторы: вы указываете классы карточки, названия, даты, места (находятся через inspect_site.py).
Режим "auto" пробует сначала JSON-LD, потом селекторы.

Как добавить сайт: скопируйте блок в SITES, замените адрес и селекторы, включите ENABLE_SITE_PARSER в config.py.
"""
import json
import os
import re
import time
from datetime import datetime, date, timedelta

import requests
from bs4 import BeautifulSoup

from processing import make_event, PERM_TZ

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}

# ---------- НАСТРОЙКИ САЙТОВ ----------
SITES = [
    {
        "name": "tuki-luki",                    # метка источника в данных
        "url": "https://tuki-luki.ru/afisha",   # страница со списком событий
        "base_url": "https://tuki-luki.ru",     # чтобы превращать /play/1 в полную ссылку
        "mode": "css",                          # на странице нет JSON-LD, поэтому только селекторы
        "card": ".t-card__col",                 # карточка события
        "title": ".t-card__title",              # название
        "date": ".t-card__uptitle",             # дата и время, например "31 октября (сб) 11:00, 14:00"
        "descr": ".t-card__descr",              # краткое описание (можно не указывать)
        "place": "",                            # место на карточке (можно не указывать)
        "venue": "Театр кукол «Туки-Луки»",     # название театра: показывается на карточке сайта
        "address": "",                          # адрес автоматически определяется через 2ГИС
        "category_hint": "театр",               # подсказка категории: попадёт в "Концерты и театр"
    },
    {
        "name": "perm-tuz",
        "url": "https://permtuz.ru/afisha/",
        "base_url": "https://permtuz.ru",
        "mode": "links",                        # режим без классов: карточка = блок вокруг ссылки на спектакль, где есть дата
        "link_pattern": "/repertoire/",         # ссылки на спектакли содержат этот кусок адреса
        "page_param": "PAGEN_1",                # постраничная афиша: ?PAGEN_1=2, 3... (Bitrix); пусто - только 1-я страница
        "max_pages": 3,
        "venue": "Пермский театр юного зрителя (ТЮЗ)",
        "address": "",                          # адрес автоматически определяется через 2ГИС
        "category_hint": "театр",
    },
]
# --------------------------------------

PAGE_DELAY = 0.5      # пауза между открытием страниц спектаклей, секунд

MONTHS = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
          "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12}
MONTHS_RE = "|".join(MONTHS)
DATE_RE = re.compile(rf"\d{{1,2}}\.\d{{2}}(\.\d{{2,4}})?|\d{{1,2}}\s+({MONTHS_RE})", re.I)
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})")


def parse_date(text, today=None):
    """Понимает '12.10.2026 19:00', '12.10 19:00', '12 октября 19:00', '12 октября 2026'. Иначе None."""
    today = today or date.today()
    text = (text or "").lower()
    m = re.search(r"(\d{1,2})\.(\d{2})(?:\.(\d{2,4}))?", text)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), m.group(3)
    else:
        m = re.search(rf"(\d{{1,2}})\s+({MONTHS_RE})(?:\s+(\d{{4}}))?", text)
        if not m:
            return None
        day, month, year = int(m.group(1)), MONTHS[m.group(2)], m.group(3)
    year = int(year) + 2000 if year and len(year) == 2 else int(year) if year else None
    try:
        if year is None:
            year = today.year
            if date(year, month, day) < today - timedelta(days=30):
                year += 1                       # дата без года, уже прошла - значит, в следующем году
        t = TIME_RE.search(text)
        hour, minute = (int(t.group(1)), int(t.group(2))) if t else (0, 0)
        return datetime(year, month, day, hour, minute)
    except ValueError:
        return None


def parse_all_times(text, today=None):
    """'31 октября 11:00, 14:00' -> [31.10 11:00, 31.10 14:00]. Без времени - одна запись на 00:00."""
    first = parse_date(text, today)
    if not first:
        return []
    found = TIME_RE.findall(text or "")
    times = []
    for h, m in found:
        try:
            times.append(first.replace(hour=int(h), minute=int(m)))
        except ValueError:
            pass
    return times or [first]



def _abs(href, base_url):
    if not href:
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return base_url.rstrip("/") + href
    return href


# ---------- режим 1: JSON-LD ----------
def _walk(node):
    if isinstance(node, list):
        for x in node:
            yield from _walk(x)
    elif isinstance(node, dict):
        yield node
        for v in node.values():
            if isinstance(v, (list, dict)):
                yield from _walk(v)


def parse_jsonld(html, site):
    soup = BeautifulSoup(html, "html.parser")
    events, seen = [], set()
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for node in _walk(data):
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            if not any(isinstance(t, str) and t.endswith("Event") for t in types):
                continue
            try:
                start = datetime.fromisoformat(str(node["startDate"]).replace("Z", "+00:00"))
            except (KeyError, ValueError):
                continue
            if start.tzinfo:
                start = start.astimezone(PERM_TZ)
            loc = node.get("location")
            loc = loc[0] if isinstance(loc, list) and loc else loc
            place = ""
            if isinstance(loc, dict):
                addr = loc.get("address")
                addr = addr.get("streetAddress", "") if isinstance(addr, dict) else (addr or "")
                place = ", ".join(x for x in [loc.get("name", ""), addr] if x)
            img = node.get("image")
            img = img[0] if isinstance(img, list) and img else img
            img = img.get("url", "") if isinstance(img, dict) else (img or "")
            url = _abs(node.get("url", ""), site["base_url"]) or site["url"]
            key = (node.get("name"), start)
            if key in seen:
                continue
            seen.add(key)
            events.append(make_event(
                title=node.get("name", ""), start=start, url=url, source=site["name"], place=place,
                raw_category=site.get("category_hint", ""), description=node.get("description", ""),
                image=_abs(img, site["base_url"]),
                venue=site.get("venue") or (loc.get("name", "") if isinstance(loc, dict) else ""),
                address=site.get("address", "") or place,
                price="",
            ))
    return events


# ---------- режим 2: CSS-селекторы ----------
BG_RE = re.compile(r"url\(['\"]?([^'\")]+)['\"]?\)")


def find_image(card, base_url):
    """Ищет картинку в карточке: <img>, data-original (так делает Tilda) или background-image в style."""
    for el in card.find_all(True):
        for attr in ("data-original", "data-src", "data-lazy-src"):
            if el.get(attr):
                return _abs(el[attr], base_url)
    img = card.find("img")
    if img and (img.get("src") or "").strip() and not img["src"].startswith("data:"):
        return _abs(img["src"], base_url)
    for el in [card] + card.find_all(True):
        m = BG_RE.search(el.get("style") or "")
        if m:
            return _abs(m.group(1), base_url)
    return ""


def event_venue(site, text):
    """Возвращает название площадки, но не хранит её адрес вручную. Адрес найдёт 2ГИС."""
    text = (text or "").lower()
    if site.get("name") == "tuki-luki" and any(x in text for x in ("каморка", "космонавтов", "181а", "181 а")):
        return "Каморка Туки-Луки"
    return site.get("venue", "")


def parse_css(html, site):
    soup = BeautifulSoup(html, "html.parser")
    events = []
    for card in soup.select(site["card"]):
        title = card.select_one(site["title"])
        date_el = card.select_one(site["date"])
        if not title or not date_el:
            continue                            # карточка другого вида - пропускаем
        times = parse_all_times(date_el.get_text(" ", strip=True))
        if not times:
            continue
        start = times[0]
        link = card if card.name == "a" else card.find("a", href=True)
        place = card.select_one(site["place"]) if site.get("place") else None
        descr = card.select_one(site["descr"]) if site.get("descr") else None
        events.append(make_event(
            title=title.get_text(" ", strip=True), start=start,
            url=_abs(link.get("href") if link else "", site["base_url"]) or site["url"],
            source=site["name"], place=place.get_text(" ", strip=True) if place else "",
            raw_category=site.get("category_hint", ""),
            image=find_image(card, site["base_url"]),
            description=descr.get_text(" ", strip=True) if descr else "",
            venue=event_venue(site, card.get_text(" ", strip=True)), address="",
            price="", times=times,
        ))
    return events


SKIP_TEXT = ("премьера", "пушкинская карта", "купить билет", "подробнее", "билеты")


def parse_links(html, site):
    """Режим без CSS-классов: находим ссылки на спектакли (link_pattern), поднимаемся до блока с одной датой."""
    soup = BeautifulSoup(html, "html.parser")
    events, seen_cards = [], set()
    for a in soup.find_all("a", href=lambda h: h and site["link_pattern"] in h):
        card, node = None, a
        while node is not None and node.name not in ("body", "html", "[document]"):
            node = node.parent
            if node is not None and DATE_RE.search(node.get_text(" ", strip=True)):
                card = node
                break
        if card is None or id(card) in seen_cards:
            continue
        seen_cards.add(id(card))
        strings = list(card.stripped_strings)
        idx = next((i for i, t in enumerate(strings) if DATE_RE.search(t)), None)
        if idx is None:
            continue
        parts = [strings[idx]]                                 # дата и время (оно может лежать в соседних тегах)
        for t in strings[idx + 1: idx + 5]:
            if TIME_RE.search(t) or not re.search(r"\w", t):
                parts.append(t)
            else:
                break
        date_text = " ".join(parts)
        if len([t for t in strings if DATE_RE.search(t)]) > 1:
            continue                                           # захватили несколько карточек - пропускаем
        times = parse_all_times(date_text)
        links = [x for x in card.find_all("a", href=lambda h: h and site["link_pattern"] in h) if x.get_text(strip=True)]
        link = max(links, key=lambda x: len(x.get_text(strip=True))) if links else a
        title = link.get_text(" ", strip=True)
        if not times or not title:
            continue
        descr = " ".join(t for t in strings if t != title and not DATE_RE.search(t)
                         and re.search(r"\w", t) and not TIME_RE.fullmatch(t.strip(" |")) and t.lower() not in SKIP_TEXT)
        events.append(make_event(
            title=title, start=times[0], url=_abs(link.get("href"), site["base_url"]) or site["url"],
            source=site["name"], place="", raw_category=site.get("category_hint", ""), description=descr,
            image=find_image(card, site["base_url"]), venue=event_venue(site, card.get_text(" ", strip=True)), address="",
            price="", times=times,
        ))
    return events


def parse_html(html, site):
    mode = site.get("mode", "auto")
    if mode == "links":
        return parse_links(html, site)
    events = parse_jsonld(html, site) if mode in ("auto", "jsonld") else []
    if not events and mode in ("auto", "css"):
        events = parse_css(html, site)
    return events


def fetch_html(url, attempts=2, timeout=(7, 18), quiet=False):
    """Скачивает страницу. Сайт бывает медленным, поэтому до 3 попыток и увеличенный таймаут."""
    last_error = None
    for i in range(attempts):
        try:
            resp = requests.get(url, headers=BROWSER_HEADERS, timeout=timeout)
            resp.raise_for_status()
            resp.encoding = resp.apparent_encoding
            return resp.text
        except requests.RequestException as e:
            last_error = e
            if not quiet:
                print(f"    попытка {i + 1}/{attempts} не удалась: {type(e).__name__}")
            if i < attempts - 1:
                time.sleep(3 * (i + 1))
    raise last_error




def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except (OSError, ValueError):
        return default


def _save_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=1)

def fetch_events(site):
    """Первая страница афиши и, если указан page_param, следующие (до max_pages), пока появляются новые события."""
    found = parse_html(fetch_html(site["url"]), site)
    param = site.get("page_param")
    if not param:
        return found
    keys = {(e["title"], e["start"]) for e in found}
    for page in range(2, site.get("max_pages", 3) + 1):
        time.sleep(PAGE_DELAY)
        try:
            more = parse_html(fetch_html(f"{site['url']}?{param}={page}", attempts=2), site)
        except requests.RequestException:
            break
        new = [e for e in more if (e["title"], e["start"]) not in keys]
        if not new:
            break
        keys |= {(e["title"], e["start"]) for e in new}
        found += new
    return found


def collect():
    """Если сайт сейчас не отвечает, берём события из прошлого удачного запуска - они не пропадают с сайта."""
    events = []
    for site in SITES:
        cache_path = f"data/cache_{site['name']}.json"
        try:
            found = fetch_events(site)
            if found:
                _save_json(cache_path, found)
            print(f"  {site['name']}: {len(found)}")
            events += found
        except Exception as e:                   # один сайт не должен ронять весь сбор
            old = _load_json(cache_path, [])
            print(f"  {site['name']}: ошибка - {type(e).__name__}. "
                  + (f"Взяты сохранённые данные с прошлого раза: {len(old)}" if old else "Сохранённых данных нет."))
            events += old
    return events