"""Flask-сайт. Для обычного запуска используйте python run.py."""
import json
from pathlib import Path
from flask import Flask, jsonify, render_template, request
import config

app = Flask(__name__)
BASE_DIR = Path(__file__).resolve().parent
DATA = BASE_DIR / 'data' / 'events.json'


def load_events():
    try:
        return json.loads(DATA.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []


@app.route('/')
def index():
    print("APP FILE:", __file__)
    print("TEMPLATE PATH:", app.jinja_loader.searchpath)

    return render_template(
        'index.html',
        map_key=config.TWOGIS_MAPGL_KEY
    )


@app.route('/api/events')
def api_events():
    events = load_events()
    category = request.args.get('category', '')
    q = request.args.get('q', '').lower().strip()
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    if category:
        events = [e for e in events if e.get('category') == category]
    if q:
        events = [e for e in events if q in e.get('title', '').lower() or q in e.get('place', '').lower()
                  or q in e.get('venue', '').lower() or q in e.get('address', '').lower()]
    price_from = request.args.get('price_from', type=int)
    price_to = request.args.get('price_to', type=int)
    free = request.args.get('free') == '1'
    filtered = []
    for event in events:
        shows = event.get('shows') or ([{'start': t, 'price': event.get('price', ''),
                                         'price_min': event.get('price_min'),
                                         'ticket_url': event.get('ticket_url') or event.get('url', '')}
                                        for t in (event.get('times') or [event.get('start')]) if t])
        if not shows and not event.get('start'):
            if not (date_from or date_to or free or price_from is not None or price_to is not None):
                filtered.append(event)
            continue
        matching = []
        for show in shows:
            day = (show.get('start') or '')[:10]
            if date_from and (not day or day < date_from):
                continue
            if date_to and (not day or day > date_to):
                continue
            amount = show.get('price_min')
            if free and amount != 0:
                continue
            if not free and (price_from is not None or price_to is not None):
                if amount is None or (price_from is not None and amount < price_from) or (price_to is not None and amount > price_to):
                    continue
            matching.append(show)
        if matching:
            item = dict(event)
            item['shows'] = matching
            item['times'] = [x['start'] for x in matching]
            item['start'] = item['times'][0]
            # Значения карточки синхронизируем с ближайшим доступным показом.
            item['price'] = matching[0].get('price') or event.get('price', '')
            item['price_min'] = matching[0].get('price_min')
            filtered.append(item)
    return jsonify(filtered)


@app.route('/api/categories')
def api_categories():
    from collections import Counter
    counts = Counter(e.get('category', 'Другое') for e in load_events())
    return jsonify([{'name': name, 'count': count} for name, count in sorted(counts.items())])


@app.route('/api/map-places')
def api_map_places():
    """Только реальные координаты, полученные из 2ГИС."""
    places = {}
    for event in load_events():
        if event.get('lat') is None or event.get('lon') is None:
            continue
        key = (str(event.get('lat')), str(event.get('lon')))
        places[key] = {
            'name': event.get('venue') or event.get('title', 'Место проведения'),
            'address': event.get('address', ''), 'lat': event.get('lat'), 'lon': event.get('lon'),
            'building_id': event.get('building_id') or places.get(key, {}).get('building_id', ''),
            'events': places.get(key, {}).get('events', 0) + 1
        }
    return jsonify(list(places.values()))


if __name__ == '__main__':
    app.run(debug=False, use_reloader=False)
