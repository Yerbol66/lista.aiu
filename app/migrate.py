"""Простая автоматическая миграция: добавляет новые столбцы в уже существующую базу.

Новые таблицы создаёт Base.metadata.create_all(); здесь — только столбцы,
появившиеся в существующих таблицах в новых версиях LISTA. Данные не трогаются.
"""
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

# (таблица, столбец, SQL-тип, значение по умолчанию для SQLite, для других СУБД)
COLUMNS = [
    ("tests", "proctor_mode", "VARCHAR(16)", "'off'", "'off'"),
    ("tests", "proctor_limit", "INTEGER", "3", "3"),
    ("tests", "require_fullscreen", "BOOLEAN", "0", "FALSE"),
    ("tests", "block_copy", "BOOLEAN", "0", "FALSE"),
    ("tests", "single_session", "BOOLEAN", "0", "FALSE"),
    ("attempts", "violations", "INTEGER", "0", "0"),
    ("attempts", "session_token", "VARCHAR(64)", "''", "''"),
    ("tests", "question_time", "INTEGER", "0", "0"),
    ("tests", "no_backtrack", "BOOLEAN", "0", "FALSE"),
    ("tests", "require_seb", "BOOLEAN", "0", "FALSE"),
    ("tests", "seb_config_key", "VARCHAR(128)", "''", "''"),
    ("attempt_items", "shown_at", "DATETIME", None, None),  # None — столбец допускает NULL
    ("attempt_items", "locked", "BOOLEAN", "0", "FALSE"),
    ("banks", "practice", "BOOLEAN", "0", "FALSE"),
    ("banks", "practice_groups", "VARCHAR(500)", "''", "''"),
    ("questions", "qtype", "VARCHAR(16)", "'single'", "'single'"),
    ("questions", "context_id", "INTEGER", None, None),
    ("questions", "solution", "TEXT", "''", "''"),
    ("questions", "gen", "TEXT", "''", "''"),
    ("options", "match", "TEXT", "''", "''"),
    ("tests", "composition", "VARCHAR(16)", "''", "''"),
    ("attempt_items", "payload", "TEXT", None, None),
    ("attempt_items", "response", "TEXT", None, None),
    ("attempt_items", "points", "INTEGER", "0", "0"),
    ("attempt_items", "max_points", "INTEGER", "1", "1"),
]

# Действия после добавления столбца (заполнить значения для старых данных)
AFTER = {
    "attempt_items.points": "UPDATE attempt_items SET points = CASE WHEN is_correct THEN 1 ELSE 0 END",
}


def migrate(engine: Engine) -> list[str]:
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    sqlite = engine.dialect.name == "sqlite"
    added = []
    with engine.begin() as conn:
        for table, col, typ, d_sqlite, d_other in COLUMNS:
            if table not in tables:
                continue
            existing = {c["name"] for c in insp.get_columns(table)}
            if col in existing:
                continue
            default = d_sqlite if sqlite else d_other
            if default is None:
                if not sqlite and typ == "DATETIME":
                    typ = "TIMESTAMP"
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {typ}"))
            else:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {typ} NOT NULL DEFAULT {default}"))
            added.append(f"{table}.{col}")
            if f"{table}.{col}" in AFTER:
                conn.execute(text(AFTER[f"{table}.{col}"]))
    return added
