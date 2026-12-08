"""Настройки приложения. Всё можно переопределить переменными окружения."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("LISTA_DATA_DIR", BASE_DIR.parent / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.environ.get("LISTA_DATABASE_URL", f"sqlite:///{DATA_DIR / 'lista.db'}")

# Начальная учётная запись преподавателя (создаётся при первом запуске)
ADMIN_LOGIN = os.environ.get("LISTA_ADMIN_LOGIN", "admin")
ADMIN_PASSWORD = os.environ.get("LISTA_ADMIN_PASSWORD", "admin")

APP_TITLE = os.environ.get("LISTA_TITLE", "LISTA — система обучения и тестирования")
ORG_NAME = os.environ.get("LISTA_ORG", "Международный университет Астана")


def _secret_key() -> str:
    """Секрет для подписи cookie-сессий: из окружения или из файла в data/."""
    env = os.environ.get("LISTA_SECRET_KEY")
    if env:
        return env
    f = DATA_DIR / "secret.key"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
    return f.read_text().strip()


SECRET_KEY = _secret_key()
