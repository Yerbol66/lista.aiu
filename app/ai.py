"""ИИ-помощник: ответы на вопросы по заданию и генерация новых заданий.

Работает через DeepSeek API (формат OpenAI: POST {base_url}/chat/completions).
Подойдёт и любой другой OpenAI-совместимый сервис — достаточно сменить адрес и модель.

ГДЕ УКАЗАТЬ API-КЛЮЧ (любой способ):
  1) в интерфейсе: «Настройки» → «ИИ-помощник» → поле «API-ключ» (хранится в базе, в папке data/);
  2) переменной окружения перед запуском (главнее настройки в интерфейсе):
        Windows:      set LISTA_AI_API_KEY=sk-...
        Linux/macOS:  export LISTA_AI_API_KEY=sk-...
     Также можно задать LISTA_AI_MODEL и LISTA_AI_BASE_URL.
Ключ получают на platform.deepseek.com → API keys. В репозиторий ключ не попадает.

Ученику ИИ доступен только вне теста: в тренажёре и в разборе после сдачи. Во время
попытки он отключён на сервере. В DeepSeek уходит только текст задания и вопрос — без ФИО.
"""
from __future__ import annotations

import os
import re
from datetime import date

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import settings_store as ST
from .models import AiUsage

DEFAULT_BASE_URL = "https://api.deepseek.com"
# Имена моделей DeepSeek менялись (deepseek-chat / deepseek-reasoner сняты 24.07.2026).
# Если модель не найдена — «Настройки» → «Проверить подключение» покажет доступные имена.
DEFAULT_MODEL = "deepseek-flash"

MAX_QUESTION = 800      # символов в одном вопросе ученика
MAX_HISTORY = 6         # последних реплик диалога, которые отправляются вместе с вопросом


class AIError(Exception):
    """Понятное пользователю сообщение об ошибке ИИ."""


# ───────────────────────────── настройки ─────────────────────────────

def config(db: Session) -> dict:
    key = os.environ.get("LISTA_AI_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or ST.get(db, "ai_key")
    return {
        "key": (key or "").strip(),
        "key_from_env": bool(os.environ.get("LISTA_AI_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")),
        "model": (os.environ.get("LISTA_AI_MODEL") or ST.get(db, "ai_model") or DEFAULT_MODEL).strip(),
        "base_url": (os.environ.get("LISTA_AI_BASE_URL") or ST.get(db, "ai_base_url") or DEFAULT_BASE_URL)
        .strip().rstrip("/"),
    }


def enabled(db: Session) -> bool:
    return bool(config(db)["key"])


def students_enabled(db: Session) -> bool:
    return enabled(db) and bool(ST.get(db, "ai_students"))


def mask_key(key: str) -> str:
    return f"{key[:3]}…{key[-4:]}" if len(key) > 10 else ("задан" if key else "")


# ───────────────────────────── запросы к API ─────────────────────────────

def _request(cfg: dict, method: str, path: str, payload: dict | None, timeout: float) -> dict:
    """Один HTTP-запрос к API. Отдельной функцией — чтобы автотесты могли подменить её."""
    if not cfg["key"]:
        raise AIError("ИИ не настроен: укажите API-ключ в «Настройках».")
    try:
        r = httpx.request(method, cfg["base_url"] + path, json=payload, timeout=timeout,
                          headers={"Authorization": f"Bearer {cfg['key']}"})
    except httpx.TimeoutException:
        raise AIError("ИИ не ответил вовремя. Попробуйте ещё раз или уменьшите число заданий.")
    except httpx.HTTPError:
        raise AIError("Нет связи с сервером ИИ. Для ИИ-помощника компьютеру с LISTA нужен интернет.")
    if r.status_code >= 400:
        detail = ""
        try:
            detail = (r.json().get("error") or {}).get("message", "")
        except ValueError:
            pass
        msg = {
            401: "API-ключ не принят. Проверьте ключ в «Настройках».",
            402: "На счёте DeepSeek закончились средства — пополните баланс на platform.deepseek.com.",
            429: "Слишком много запросов к ИИ. Подождите минуту и повторите.",
        }.get(r.status_code)
        if not msg:
            msg = ("Сервер ИИ временно недоступен, повторите позже." if r.status_code >= 500
                   else f"ИИ отклонил запрос (код {r.status_code}).")
        if detail and r.status_code not in (401, 402):
            msg += f" Ответ сервера: {detail[:300]}"
        raise AIError(msg)
    try:
        return r.json()
    except ValueError:
        raise AIError("Сервер ИИ вернул непонятный ответ. Проверьте адрес API в «Настройках».")


def chat(cfg: dict, messages: list[dict], temperature: float = 0.7, max_tokens: int = 1500,
         timeout: float = 90) -> str:
    data = _request(cfg, "POST", "/chat/completions", {
        "model": cfg["model"], "messages": messages, "temperature": temperature,
        "max_tokens": max_tokens, "stream": False}, timeout)
    try:
        text = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise AIError("Сервер ИИ вернул ответ в неожиданном формате.")
    if not text.strip():
        raise AIError("ИИ вернул пустой ответ. Попробуйте ещё раз.")
    return text.strip()


def list_models(cfg: dict) -> list[str]:
    data = _request(cfg, "GET", "/models", None, 20)
    return sorted(m.get("id", "") for m in data.get("data", []) if m.get("id"))


# ───────────────────────────── дневной лимит ─────────────────────────────

def take_quota(db: Session, user) -> None:
    """Учитывает запрос ученика; при превышении дневного лимита — AIError. Преподавателя не ограничивает."""
    if user.is_teacher:
        return
    try:
        limit = int(ST.get(db, "ai_daily_limit") or 0)
    except ValueError:
        limit = 0
    day = date.today().isoformat()
    row = db.get(AiUsage, (user.id, day))
    if not row:
        row = AiUsage(user_id=user.id, day=day, count=0)
        db.add(row)
    if limit and row.count >= limit:
        raise AIError(f"Лимит вопросов к ИИ на сегодня исчерпан ({limit}). Завтра можно снова.")
    row.count += 1
    db.commit()


def used_today(db: Session, user) -> int:
    row = db.scalar(select(AiUsage).where(AiUsage.user_id == user.id, AiUsage.day == date.today().isoformat()))
    return row.count if row else 0


# ───────────────────────────── вопросы по заданию ─────────────────────────────

TYPE_NAMES = {"single": "с одним правильным ответом", "multi": "с несколькими правильными ответами",
              "match": "на соответствие"}


def task_text(v: dict, reveal: bool) -> str:
    """Задание словами для ИИ. v — данные задания (items.build_view или legacy_view).
    Без reveal правильный ответ, ответ ученика и разбор не передаются вовсе."""
    out = []
    if v.get("context"):
        out.append(f"Общий текст к заданию:\n{v['context']}")
    out.append(f"Задание ({TYPE_NAMES.get(v['type'], '')}):\n{v['text']}")
    if v["type"] == "match":
        out.append("Левый столбец:\n" + "\n".join(f"{i}) {lft['t']}" for i, lft in enumerate(v["lefts"], 1)))
        out.append("Правый столбец:\n" + "\n".join(f"{r['label']}) {r['t']}" for r in v["rights"]))
        if reveal:
            out.append("Правильные соответствия (ключ): " +
                       ", ".join(f"{i}–{lft['right_label']}" for i, lft in enumerate(v["lefts"], 1)))
            if v.get("answered"):
                out.append("Ответ ученика: " + ", ".join(
                    f"{i}–{lft['chosen_label'] or '?'}" for i, lft in enumerate(v["lefts"], 1)))
    else:
        out.append("Варианты:\n" + "\n".join(f"{o['letter']}) {o['t']}" for o in v["options"]))
        if reveal:
            out.append("Правильный ответ (ключ): " + ", ".join(o["letter"] for o in v["options"] if o["c"]))
            if v.get("answered"):
                chosen = [o["letter"] for o in v["options"] if o.get("sel")]
                out.append("Ответ ученика: " + (", ".join(chosen) if chosen else "нет ответа"))
    if reveal and v.get("solution"):
        out.append(f"Разбор из банка заданий:\n{v['solution']}")
    return "\n\n".join(out)


def tutor_messages(task: str, question: str, history: list[dict], reveal: bool, teacher: bool) -> list[dict]:
    system = (
        "Ты — доброжелательный репетитор в учебной системе LISTA. Отвечай на языке вопроса "
        "(русский или казахский), понятно и по шагам, без воды. Формулы пиши в LaTeX: $...$ в строке, "
        "$$...$$ отдельной строкой. Не используй заголовки и таблицы Markdown. Обсуждай только это задание "
        "и нужную для него теорию; на посторонние просьбы вежливо откажи.\n"
    )
    if teacher:
        system += ("Собеседник — преподаватель. Помоги проверить задание: верен ли ключ, корректны ли условие "
                   "и варианты, нет ли второго подходящего ответа; предложи улучшения и похожие задания.")
    elif reveal:
        system += ("Ученик уже ответил (или смотрит разбор после теста). Можно объяснить решение полностью "
                   "и разобрать ошибку ученика. Ключ взят из банка; если уверен, что ключ ошибочен, "
                   "скажи об этом осторожно и посоветуй уточнить у преподавателя.")
    else:
        system += ("Ученик ещё НЕ ответил. Не называй правильный ответ: ни букву варианта, ни итоговое число "
                   "или выражение — даже если ученик прямо просит. Давай наводящие подсказки: какую идею или "
                   "формулу применить, как сделать первый шаг, на что обратить внимание. Пусть доведёт решение сам.")
    msgs = [{"role": "system", "content": system + "\n\n" + task}]
    for h in history[-MAX_HISTORY:]:
        if h.get("role") in ("user", "assistant") and isinstance(h.get("content"), str):
            msgs.append({"role": h["role"], "content": h["content"][:3000]})
    msgs.append({"role": "user", "content": question[:MAX_QUESTION]})
    return msgs


# ───────────────────────────── генерация заданий ─────────────────────────────

LEVELS = {
    "easy": ("базовый", "одно-два действия, прямое применение определения, формулы или правила"),
    "medium": ("средний", "2–4 шага, типичная задача контрольной работы или ЕНТ"),
    "hard": ("сложный", "несколько шагов, нужна идея или сочетание тем; уровень олимпиадной разминки "
                        "или самых трудных заданий ЕНТ"),
}
KINDS = {
    "single": "все задания — с одним правильным ответом (<question>)",
    "multi": "все задания — с несколькими правильными ответами (<multi>)",
    "match": "все задания — на соответствие (<match>)",
    "mix": "примерно 60% с одним ответом (<question>), 20% с несколькими (<multi>), 20% на соответствие (<match>)",
}

FORMAT_RULES = r"""Формат вывода — ТОЛЬКО задания в формате банка LISTA, без пояснений до и после, без Markdown,
без нумерации, без ```. Каждый тег — с начала строки. Между заданиями — пустая строка.

С одним правильным ответом: ПЕРВЫЙ <variant> — правильный, всего 4 варианта.
<question>Текст задания
<variant>правильный ответ
<variant>неверный
<variant>неверный
<variant>неверный
<solution>Краткий разбор решения (2–5 предложений, с формулами).

С несколькими правильными ответами: 5–6 вариантов, правильные помечены «+» (их 2–3).
<multi>Текст задания
<variant+>верный
<variant>неверный
<variant+>верный
<variant>неверный
<variant>неверный
<solution>Разбор.

На соответствие: 3–4 пары «левое === правое» и одна лишняя правая часть «=== ...».
<match>Установите соответствие между ...
<pair>левое 1 === правое 1
<pair>левое 2 === правое 2
<pair>левое 3 === правое 3
<pair>=== лишнее правое
<solution>Разбор.

Правила:
- Формулы — в LaTeX внутри $...$; фигурные скобки обычные (не удваивать).
- Сначала реши каждое задание сам и убедись, что ответ верный и единственный (для <question>).
- Неверные варианты правдоподобные: типичные ошибки учеников (знак, забытый множитель, перепутанная формула).
- Варианты не повторяются; нет вариантов «все ответы верны» / «нет правильного ответа».
- Тексты самостоятельные и новые, не копии примеров; без картинок и ссылок на рисунок.
- Не используй теги <topic>, <vars>, <context>."""


def generate_messages(subject: str, topic: str, level: str, count: int, kind: str, lang: str,
                      notes: str, examples: str, existing: list[str]) -> list[dict]:
    lvl_name, lvl_desc = LEVELS.get(level, LEVELS["medium"])
    lang_line = "на казахском языке" if lang == "kk" else "на русском языке"
    user = [f"Составь {count} новых тестовых заданий {lang_line}.",
            f"Предмет / банк: {subject}." if subject else "",
            f"Тема: {topic}.",
            f"Уровень сложности: {lvl_name} — {lvl_desc}.",
            f"Типы: {KINDS.get(kind, KINDS['single'])}."]
    if notes.strip():
        user.append(f"Пожелания преподавателя: {notes.strip()[:1000]}")
    if examples.strip():
        user.append("Примеры заданий этого банка (для стиля и уровня, не копировать):\n" + examples.strip()[:3000])
    if existing:
        user.append("Уже есть в банке — не повторяй эти задания:\n" + "\n".join(f"- {t}" for t in existing))
    system = ("Ты — опытный методист и автор тестовых заданий для школ и вузов Казахстана. "
              "Составляешь корректные задания с однозначным ключом.\n\n" + FORMAT_RULES)
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(x for x in user if x)}]


_FIRST_TAG = re.compile(r"^\s*<\s*(question|multi|match)\b", re.IGNORECASE | re.MULTILINE)


def clean_generated(text: str) -> str:
    """Убирает обёртки ```...``` и текст до первого задания."""
    text = re.sub(r"^\s*```[a-zA-Z]*\s*$", "", text, flags=re.MULTILINE)
    m = _FIRST_TAG.search(text)
    if m:
        text = text[m.start():]
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
