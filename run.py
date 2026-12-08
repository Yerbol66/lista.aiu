"""Запуск сервера LISTA в локальной сети.

    python run.py                 # порт 8000, доступ со всех компьютеров сети
    python run.py --port 8080
    python run.py --host 127.0.0.1  # только с этого компьютера
"""
import argparse
import socket

import uvicorn


def lan_ips() -> list[str]:
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # пакет не отправляется — только выбор интерфейса
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="LISTA — локальная система обучения и тестирования")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--workers", type=int, default=1)
    args = ap.parse_args()

    print("\n  LISTA запущена. Откройте в браузере:")
    print(f"    на этом компьютере:  http://127.0.0.1:{args.port}")
    if args.host == "0.0.0.0":
        for ip in lan_ips():
            print(f"    для студентов:       http://{ip}:{args.port}")
    print("  Остановить: Ctrl+C\n")
    uvicorn.run("app.main:app", host=args.host, port=args.port, workers=args.workers, log_level="warning")
