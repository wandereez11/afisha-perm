"""Единый последовательный запуск: сначала обновление афиши, затем сайт."""
import sys
import webbrowser
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    import os
    os.chdir(ROOT)

    print("=== ШАГ 1. ОБНОВЛЕНИЕ АФИШИ ===", flush=True)
    print("Сначала собираем события, цены и адреса. После этого откроется сайт.\n", flush=True)
    try:
        import update
        update.main()
    except Exception as error:
        print(f"Критическая ошибка обновления: {type(error).__name__}: {error}", flush=True)
        print("Проверьте data/report.txt и сообщения выше. Сайт всё равно будет запущен на последних сохранённых данных.", flush=True)

    print("\n=== ШАГ 2. ЗАПУСК САЙТА ===", flush=True)
    from app import app
    webbrowser.open("http://127.0.0.1:5000")
    print("Сайт на этом компьютере: http://127.0.0.1:5000", flush=True)
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        lan_ip = sock.getsockname()[0]
        sock.close()
        print(f"С телефона в той же Wi-Fi сети: http://{lan_ip}:5000", flush=True)
    except OSError:
        print("Не удалось определить IP компьютера для телефона.", flush=True)
    app.run(host="0.0.0.0", port=5000, debug=False, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
