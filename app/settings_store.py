"""Настройки системы, которые преподаватель меняет в интерфейсе (хранятся в базе)."""
from sqlalchemy.orm import Session

from .models import Setting

DEFAULTS = {
    "reg_open": "",          # "1" — самостоятельная регистрация учеников открыта
    "reg_code": "",          # код приглашения (пусто — не нужен)
    "reg_group": "ЕНТ",      # группа для зарегистрировавшихся; к ней добавляется класс: ЕНТ-11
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
