
"""Единый запуск: обновление афиши и запуск сайта."""

import os
import socket
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def open_browser():
    time.sleep(1.5)
    webbrowser.open("http://127.0.0.1:5000")


def main():
    os.chdir(ROOT)

    print("=== ШАГ 1. ОБНОВЛЕНИЕ АФИШИ ===", flush=True)

    try:
        import update
        update.main()
    except Exception as error:
        print(
            f"Ошибка обновления: {type(error).__name__}: {error}",
            flush=True
        )
        print("Используем последние сохранённые данные.", flush=True)

    print("\n=== ШАГ 2. ЗАПУСК САЙТА ===", flush=True)

    from app import app

    threading.Thread(
        target=open_browser,
        daemon=True
    ).start()

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        lan_ip = sock.getsockname()[0]
        sock.close()

        print(f"Компьютер: http://127.0.0.1:5000")
        print(f"Телефон и ноутбук: http://{lan_ip}:5000")

    except OSError:
        print("Не удалось определить локальный IP.")

    app.run(
        host="0.0.0.0",
        port=5000,
        debug=False,
        use_reloader=False,
        threaded=True
    )


if __name__ == "__main__":
    main()
