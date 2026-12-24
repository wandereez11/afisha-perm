"""Поиск адресов и координат площадок через 2ГИС Places API и Geocoder API."""
import json
import re
import time
from pathlib import Path
from difflib import SequenceMatcher

import requests

ITEMS_URL = "https://catalog.api.2gis.com/3.0/items"
GEOCODE_URL = "https://catalog.api.2gis.com/3.0/items/geocode"
CACHE_PATH = Path(__file__).resolve().parents[1] / "data" / "twogis_cache.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; PermAfisha/1.2)"}
CACHE_VERSION = "v4:"
FIELDS = "items.point,items.full_address_name,items.address,items.rubrics"


def _norm(value):
    value = (value or "").lower().replace("ё", "е")
    value = re.sub(r"[^а-яa-z0-9]+", " ", value)
    return " ".join(value.split())


def _load_cache():
    try:
        value = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache):
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CACHE_PATH)


def _address(item):
    value = item.get("full_address_name") or item.get("full_name") or item.get("address_name") or ""
    if not value and isinstance(item.get("address"), dict):
        address = item["address"]
        value = address.get("formatted") or address.get("name") or ""
    return value


def _point(item):
    point = item.get("point") or {}
    lat, lon = point.get("lat"), point.get("lon")
    if lat is not None and lon is not None:
        return lat, lon
    centroid = (item.get("geometry") or {}).get("centroid", "")
    match = re.search(r"POINT\s*\(\s*([\d.\-]+)\s+([\d.\-]+)\s*\)", str(centroid))
    if match:
        return float(match.group(2)), float(match.group(1))
    return None, None


def _result(item):
    address = _address(item)
    lat, lon = _point(item)
    if not address or lat is None or lon is None:
        return None
    return {"address": address, "lat": lat, "lon": lon,
            "name": item.get("name", ""), "id": item.get("id", "")}


def _get_items(url, params, api_key):
    request_params = dict(params)
    request_params.update({"key": api_key, "locale": "ru_RU", "fields": FIELDS})
    response = requests.get(url, params=request_params, headers=HEADERS, timeout=(5, 12))
    response.raise_for_status()
    payload = response.json()
    code = payload.get("meta", {}).get("code")
    if code not in (None, 200):
        raise RuntimeError(f"2ГИС API вернул код {code}")
    return payload.get("result", {}).get("items", [])


def _search_address(query, api_key):
    """Для адресов используем Geocoder API, а не поиск организаций."""
    items = _get_items(GEOCODE_URL, {"q": query, "page_size": 3}, api_key)
    for item in items:
        found = _result(item)
        if found:
            return found
    return None


def _search_organization(query, api_key):
    items = _get_items(ITEMS_URL, {"q": query, "page_size": 10}, api_key)
    query_tokens = [token for token in _norm(query).split() if len(token) > 2 and token != "пермь"]
    candidates = []
    for item in items:
        found = _result(item)
        if not found:
            continue
        name_norm = _norm(item.get("name", ""))
        address_norm = _norm(found["address"])
        combined = name_norm + " " + address_norm
        hits = sum(token in combined for token in query_tokens)
        coverage = hits / max(1, len(query_tokens))
        ratio = SequenceMatcher(None, _norm(query), combined).ratio()
        candidates.append((coverage, ratio, found))
    if not candidates:
        return None
    candidates.sort(key=lambda row: (row[0], row[1]), reverse=True)
    best = candidates[0]
    # Не выбираем случайный объект при слабом совпадении.
    if best[0] < 0.5:
        return None
    if len(candidates) > 1 and best[0] == candidates[1][0] and best[1] - candidates[1][1] < 0.025:
        return None
    return best[2]



def _search_building_id(address, api_key):
    """Получает именно ID здания, а не ID организации/филиала."""
    if not address:
        return ""
    query = address if "перм" in address.lower() else f"{address}, Пермь"
    items = _get_items(ITEMS_URL, {"q": query, "type": "building", "page_size": 5}, api_key)
    query_norm = _norm(query)
    candidates = []
    for item in items:
        if item.get("type") != "building" or not item.get("id"):
            continue
        candidate_address = _address(item) or item.get("name", "")
        candidate_norm = _norm(candidate_address)
        ratio = SequenceMatcher(None, query_norm, candidate_norm).ratio()
        query_tokens = [x for x in query_norm.split() if len(x) > 2 and x != "пермь"]
        hits = sum(x in candidate_norm for x in query_tokens)
        coverage = hits / max(1, len(query_tokens))
        candidates.append((coverage, ratio, str(item["id"])))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    best = candidates[0]
    # Не выбираем здание по слабому совпадению, чтобы не подсветить соседний дом.
    return best[2] if best[0] >= 0.6 and best[1] >= 0.45 else ""

def _queries_for(event):
    source = event.get("source", "")
    venue = (event.get("venue") or "").strip()
    address = (event.get("address") or "").strip()
    place = (event.get("place") or "").strip()

    if source == "tuki-luki":
        if "каморка" in venue.lower() or "каморка" in place.lower():
            return [("org", "Каморка Туки-Луки, Пермь"), ("org", "Каморка, Пермь")]
        return [("org", "Театр кукол Туки-Луки, Пермь"), ("org", "Туки-Луки, Пермь")]
    if source == "perm-tuz":
        return [("org", "Пермский театр юного зрителя, Пермь"), ("org", "ТЮЗ Пермь")]

    queries = []
    # Сначала полный адрес из карточки, затем короткий адрес.
    for value in (place, address):
        value = value.strip(" ,")
        if value:
            query = value if "перм" in value.lower() else f"{value}, Пермь"
            pair = ("address", query)
            if pair not in queries:
                queries.append(pair)
    if venue:
        queries.append(("org", f"{venue}, Пермь"))
    return queries


def _find_place(queries, api_key):
    last_error = None
    for kind, query in queries:
        try:
            found = _search_address(query, api_key) if kind == "address" else _search_organization(query, api_key)
            if found:
                return found
        except (requests.RequestException, ValueError, RuntimeError) as error:
            last_error = error
        time.sleep(0.08)
    if last_error:
        raise last_error
    return None


def enrich_events(events, api_key):
    if not api_key:
        print("2ГИС: ключ не задан; сохраняем адреса из источников")
        return 0

    cache = _load_cache()
    changed = 0
    unique_queries = {}
    for event in events:
        queries = _queries_for(event)
        if queries:
            cache_key = CACHE_VERSION + "|".join(kind + ":" + _norm(query) for kind, query in queries)
            unique_queries.setdefault(cache_key, queries)

    found_count = 0
    failed_count = 0
    for cache_key, queries in unique_queries.items():
        if cache_key in cache:
            continue
        try:
            found = _find_place(queries, api_key)
            if found:
                cache[cache_key] = found
                found_count += 1
            else:
                failed_count += 1
                print(f"2ГИС: площадка не найдена: {queries[0][1]}")
        except (requests.RequestException, ValueError, RuntimeError) as error:
            failed_count += 1
            print(f"2ГИС: ошибка запроса {queries[0][1]}: {type(error).__name__}: {error}")

    # Отдельно запрашиваем тип=building: ID организации не обязательно совпадает
    # с ID контура здания, который принимает MapGL setSelectedObjects().
    for cache_key in unique_queries:
        place = cache.get(cache_key) or {}
        if place.get("address") and not place.get("building_id"):
            try:
                building_id = _search_building_id(place["address"], api_key)
                if building_id:
                    place["building_id"] = building_id
                    cache[cache_key] = place
            except (requests.RequestException, ValueError, RuntimeError) as error:
                print(f"2ГИС: не удалось получить ID здания для {place.get('address', '')}: {type(error).__name__}")

    for event in events:
        queries = _queries_for(event)
        if not queries:
            continue
        cache_key = CACHE_VERSION + "|".join(kind + ":" + _norm(query) for kind, query in queries)
        place = cache.get(cache_key) or {}
        if place.get("address") and place.get("lat") is not None and place.get("lon") is not None:
            # Не затираем точный адрес, уже полученный от источника события.
            # Для кинотеатров это особенно важно: геокодер иногда возвращает
            # слишком общий адрес (например, только «Пермь»).
            if not event.get("address"):
                event["address"] = place["address"]
            event["lat"] = place["lat"]
            event["lon"] = place["lon"]
            event["twogis_id"] = place.get("id", "")
            event["building_id"] = place.get("building_id", "")
            changed += 1

    _save_cache(cache)
    building_count = sum(1 for event in events if event.get("building_id"))
    print(f"2ГИС: адреса и координаты добавлены {changed} событиям; ID зданий: {building_count}; уникальных площадок: {len(unique_queries)}, новых совпадений: {found_count}, не найдено: {failed_count}")
    return changed
