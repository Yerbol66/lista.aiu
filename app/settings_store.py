"""Настройки системы, которые преподаватель меняет в интерфейсе (хранятся в базе)."""
from sqlalchemy.orm import Session

from .models import Setting

DEFAULTS = {
    "reg_open": "",          # "1" — самостоятельная регистрация учеников открыта
    "reg_code": "",          # код приглашения (пусто — не нужен)
    "reg_group": "ЕНТ",      # группа для зарегистрировавшихся; к ней добавляется класс: ЕНТ-11
    # ИИ-помощник (DeepSeek). Ключ можно задать и переменной окружения LISTA_AI_API_KEY — она главнее.
    "ai_key": "",            # API-ключ
    "ai_model": "",          # пусто — модель по умолчанию из app/ai.py
    "ai_base_url": "",       # пусто — https://api.deepseek.com
    "ai_students": "1",      # "1" — помощник доступен ученикам (в тренажёре и в разборе после теста)
    "ai_hints": "1",         # "1" — в тренажёре можно спросить подсказку ещё до ответа
    "ai_daily_limit": "20",  # вопросов к ИИ в день на одного ученика (0 — без ограничения)
}


def get(db: Session, key: str) -> str:
    s = db.get(Setting, key)
    return s.value if s else DEFAULTS.get(key, "")


def put(db: Session, key: str, value: str) -> None:
    s = db.get(Setting, key)
    if s:
        s.value = value
    else:
        db.add(Setting(key=key, value=value))
