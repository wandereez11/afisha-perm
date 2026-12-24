"""Сбор афиши: Timepad -> сайты -> билетные операторы -> квесты -> 2ГИС."""
import json
import os
from collections import Counter, defaultdict

import config
from processing import process, reject_reason
from collectors import timepad, demo, site_parser, topkvestov, kassy, tuki_prices, twogis, cinema_park


def write_report(events, result):
    lines = []
    raw_cats = Counter()
    for event in events:
        for raw in (event.get('raw_category') or '').split(','):
            if raw.strip():
                raw_cats[raw.strip().lower()] += 1
    lines.append('КАТЕГОРИИ ИСТОЧНИКА:')
    for name, count in raw_cats.most_common():
        lines.append(f'  {count:4d}  {name}')
    lines.append('\nКАТЕГОРИИ НА САЙТЕ:')
    for name, count in Counter(e.get('category', 'Другое') for e in result).most_common():
        lines.append(f'  {count:4d}  {name}')
    lines.append('\nСОБЫТИЯ НА САЙТЕ:')
    groups = defaultdict(list)
    for event in result:
        groups[event.get('category', 'Другое')].append(event)
    for category, items in groups.items():
        lines.append(f'\n=== {category} ({len(items)}) ===')
        for event in items:
            lines.append(f"  {event.get('title', '')[:70]} | показов: {len(event.get('shows', []))}")
    lines.append('\nОТБРОШЕНО:')
    for event in events:
        reason = reject_reason(event)
        if reason and reason != 'уже прошло':
            lines.append(f"  [{reason}] {event.get('title', '')[:70]}")
    os.makedirs('data', exist_ok=True)
    with open('data/report.txt', 'w', encoding='utf-8') as file:
        file.write('\n'.join(lines))


def main():
    events = []
    # 1. Timepad первым. При временной сетевой ошибке используем последний успешный сбор.
    timepad_cache = 'data/cache_timepad.json'
    if config.TOKEN:
        try:
            raw = timepad.collect(config.TOKEN, config.CITY, config.MAX_EVENTS)
            if raw:
                os.makedirs('data', exist_ok=True)
                with open(timepad_cache, 'w', encoding='utf-8') as file:
                    json.dump(raw, file, ensure_ascii=False, indent=2)
            print('Timepad:', len(raw))
            events += raw
        except Exception as error:
            print(f'Timepad: ошибка {type(error).__name__}: {error}; проверяем кэш')
            try:
                with open(timepad_cache, encoding='utf-8') as file:
                    cached = json.load(file)
                print('Timepad: использован сохранённый сбор:', len(cached))
                events += cached
            except (OSError, ValueError):
                print('Timepad: сохранённых данных пока нет')
    elif config.USE_DEMO_IF_NO_TOKEN:
        events += demo.collect()
    else:
        print('Timepad: пропущен — вставьте токен в config.py (строка TOKEN)')

    # 2. Сайты театров.
    if config.ENABLE_SITE_PARSER:
        try:
            parsed = site_parser.collect()
            print('Парсер сайтов:', len(parsed))
            events += parsed
        except Exception as error:
            print(f'Парсеры сайтов: ошибка {type(error).__name__}; продолжаем')
        # Цены берём у билетных операторов, а не с внутренних страниц театров.
        try:
            kassy.fill_theatre_prices(events)
        except Exception as error:
            print(f'Кассы Ру: ошибка {type(error).__name__}')
        try:
            tuki_prices.fill_prices(events)
        except Exception as error:
            print(f'Qtickets: ошибка {type(error).__name__}')

    # 3. Кино: возвращаем проверенный парсер Синема Парк (Семья и Планета).
    try:
        cinema_events = cinema_park.collect(days=7)
        with open('data/cache_cinema_park.json', 'w', encoding='utf-8') as file:
            json.dump(cinema_events, file, ensure_ascii=False, indent=2)
        print('Синема Парк: найдено сеансов:', len(cinema_events))
        events += cinema_events
    except Exception as error:
        print(f'Синема Парк: ошибка {type(error).__name__}: {error}; проверяем кэш')
        try:
            with open('data/cache_cinema_park.json', encoding='utf-8') as file:
                cached = json.load(file)
            print('Синема Парк: использован сохранённый каталог:', len(cached))
            events += cached
        except (OSError, ValueError):
            print('Синема Парк: сохранённых данных пока нет')

    # 3. Квесты.
    if config.ENABLE_TOPKVESTOV:
        try:
            quests = topkvestov.collect()
            print('ТОП Квестов:', len(quests))
            if quests:
                with open('data/cache_topkvestov.json', 'w', encoding='utf-8') as file:
                    json.dump(quests, file, ensure_ascii=False, indent=2)
            events += quests
        except Exception as error:
            print(f'ТОП Квестов: ошибка {type(error).__name__}; пробуем кэш')
            try:
                with open('data/cache_topkvestov.json', encoding='utf-8') as file:
                    cached = json.load(file)
                print('Используем сохранённый каталог квестов:', len(cached))
                events += cached
            except (OSError, ValueError):
                print('Кэш TOP Kvestov отсутствует')

    # 4. Адреса и координаты 2ГИС.
    try:
        twogis.enrich_events(events, config.TWOGIS_API_KEY)
    except Exception as error:
        print(f'2ГИС: ошибка {type(error).__name__}; остаются исходные адреса')

    result = process(events)
    print('Собрано:', len(events), '| после обработки:', len(result))
    os.makedirs('data', exist_ok=True)
    temp_path = 'data/events.json.tmp'
    with open(temp_path, 'w', encoding='utf-8') as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
    os.replace(temp_path, 'data/events.json')
    write_report(events, result)
    print('Отчёт: data/report.txt')


if __name__ == '__main__':
    main()
