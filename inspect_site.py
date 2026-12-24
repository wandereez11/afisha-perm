"""Помощник для парсера: показывает, как устроена страница афиши и какие селекторы подставить.
Запуск: python inspect_site.py https://адрес-страницы-афиши
"""
import sys
from collections import Counter

from bs4 import BeautifulSoup

from collectors.site_parser import DATE_RE, fetch_html, parse_jsonld


def analyze(html, url="https://example.com"):
    site = {"name": "test", "url": url, "base_url": url}
    print("Размер страницы:", len(html), "символов")

    ld = parse_jsonld(html, site)
    print(f"\n1) JSON-LD события: {len(ld)}")
    for e in ld[:3]:
        print("   ", e["start"], "|", e["title"])
    if ld:
        print("   -> можно ставить mode: 'jsonld' или 'auto', селекторы не нужны")

    soup = BeautifulSoup(html, "html.parser")
    counts = Counter()
    for tag in soup.find_all(True, class_=True):
        for c in tag["class"]:
            counts[(tag.name, c)] += 1
    cands = []
    for (name, c), n in counts.items():
        if n < 3:
            continue
        els = soup.find_all(name, class_=c)
        with_date = sum(1 for e in els if DATE_RE.search(e.get_text(" ", strip=True)))
        with_link = sum(1 for e in els if e.name == "a" or e.find("a", href=True))
        avg_len = sum(len(e.get_text(" ", strip=True)) for e in els) / n
        if with_date >= 0.6 * n and with_link >= 0.6 * n and 20 < avg_len < 800:
            cands.append((n, name, c, els[0]))
    cands.sort(key=lambda x: -x[0])

    print(f"\n2) Похожие на карточки события блоки (повторяются, есть дата и ссылка): {len(cands)}")
    for n, name, c, first in cands[:4]:
        print(f"\n   card: '{name}.{c}'   (штук: {n})")
        print("   пример текста:", first.get_text(" ", strip=True)[:140])
        print("   внутри:")
        shown = 0
        for child in first.find_all(True, class_=True):
            text = child.get_text(" ", strip=True)
            if 2 < len(text) <= 100 and shown < 8:
                print(f"      '.{'.'.join(child['class'])}'  ->  {text}")
                shown += 1
    if not cands and not ld:
        print("\n   Ничего не нашлось. Возможно, страница строится скриптом (JavaScript).")
        print("   Откройте F12 -> Network -> Fetch/XHR и поищите запрос с JSON-списком событий.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Использование: python inspect_site.py https://адрес-афиши")
        sys.exit(1)
    page = fetch_html(sys.argv[1])
    with open("data/page.html", "w", encoding="utf-8") as f:
        f.write(page)
    analyze(page, sys.argv[1])
