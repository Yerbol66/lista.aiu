"""Разбор банка вопросов.

Базовый формат (как раньше, правильный ответ — первый вариант):

    <topic>Нелинейные уравнения          (необязательно, действует до следующего <topic>)
    <question>Текст вопроса
    <variant>Правильный ответ
    <variant>Неправильный ответ

Дополнительно (для ЕНТ и тренажёра):

    <multi>Вопрос с несколькими правильными ответами
    <variant+>правильный          ← «+» отмечает правильные варианты
    <variant>неправильный
    <variant+>правильный

    <match>Установите соответствие
    <pair>Левая часть === Правая часть
    <pair>=== Лишний вариант справа (без пары)

    <context>Общий текст (таблица, условие) для нескольких следующих вопросов
    <question>...                 ← вопросы до <endcontext> относятся к этому тексту
    <endcontext>

    <solution>Разбор решения — показывается в тренажёре и после теста
    <vars>a = randint(2, 9); b = a*a  ← задача с параметрами: в тексте и вариантах {выражение}

В <question> тоже можно отметить правильный вариант через <variant+> — тогда он не обязан быть первым.
Теги нечувствительны к регистру; допускаются <question1>, <variant 2> и т.п.
Поддерживаются файлы .txt (UTF-8 / CP1251) и .docx.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

from . import gen

TAG_RE = re.compile(
    r"<\s*(question|multi|match|variant\s*\+|variant|pair|topic|context|endcontext|solution|vars)\s*\d*\s*>",
    re.IGNORECASE,
)
PAIR_SEP = "==="
QTAGS = {"question": "single", "multi": "multi", "match": "match"}


@dataclass
class ParsedQuestion:
    text: str
    options: list[str]  # для single: options[0] — правильный (после нормализации)
    topic: str = ""
    line_no: int = 0
    qtype: str = "single"  # single | multi | match
    correct: list[bool] = field(default_factory=list)  # для single/multi
    pairs: list[tuple[str, str]] = field(default_factory=list)  # для match: (левая, правая); левая "" — лишний
    context: str = ""
    solution: str = ""
    gen: str = ""
    _marked: bool = False


@dataclass
class ParseResult:
    questions: list[ParsedQuestion] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _clean(s: str) -> str:
    lines = [ln.rstrip() for ln in s.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip()


def _validate(q: ParsedQuestion, label: str) -> str | None:
    if not q.text:
        return "пустой текст вопроса"
    if q.qtype == "match":
        real = [p for p in q.pairs if p[0]]
        if len(real) < 2:
            return "в задании на соответствие нужно минимум две пары"
        if any(not p[1] for p in q.pairs):
            return "у пары нет правой части (разделитель ===)"
        rights = [p[1].strip().lower() for p in q.pairs]
        if len(set(rights)) != len(rights):
            return "правые части пар повторяются"
        if q.gen:
            return "задания на соответствие с параметрами пока не поддерживаются"
        return None
    if len(q.options) < 2:
        return "меньше двух вариантов ответа"
    if any(not o for o in q.options):
        return "есть пустой вариант ответа"
    n = sum(q.correct)
    if q.qtype == "single" and n != 1:
        return "в вопросе с одним ответом отмечено несколько правильных (<variant+>)"
    if q.qtype == "multi":
        if n < 1:
            return "не отмечено ни одного правильного варианта (<variant+>)"
        if n == len(q.options):
            return "все варианты отмечены правильными"
    if not q.gen:
        norm = [o.strip().lower() for o in q.options]
        if len(set(norm)) != len(norm):
            corr = {norm[i] for i in range(len(norm)) if q.correct[i]}
            wrong = {norm[i] for i in range(len(norm)) if not q.correct[i]}
            if corr & wrong:
                return "правильный ответ совпадает с неправильным"
    else:
        err = gen.check(q.text, q.options, q.gen)
        if err:
            return f"ошибка в параметрах: {err}"
    return None


def parse_text(text: str) -> ParseResult:
    res = ParseResult()
    text = text.lstrip("﻿")
    matches = list(TAG_RE.finditer(text))
    if not any(m.group(1).lower() in QTAGS for m in matches):
        res.errors.append("Не найдено ни одного тега <question>, <multi> или <match>. Проверьте формат файла.")
        return res
    tokens = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        tag = re.sub(r"\s+", "", m.group(1).lower())
        tokens.append((tag, _clean(text[m.end():end]), text.count("\n", 0, m.start()) + 1))

    topic, context = "", ""
    current: ParsedQuestion | None = None
    counter = 0

    def flush():
        nonlocal counter
        if current is None:
            return
        counter += 1
        label = f"Вопрос №{counter} (строка {current.line_no})"
        if current.qtype in ("single", "multi"):
            if current.qtype == "single" and not current._marked and current.options:  # классика: первый — правильный
                current.correct = [i == 0 for i in range(len(current.options))]
            if current.qtype == "single" and current.correct and current.correct.count(True) == 1:
                k = current.correct.index(True)  # нормализация: правильный — первым
                current.options.insert(0, current.options.pop(k))
                current.correct = [i == 0 for i in range(len(current.options))]
        err = _validate(current, label)
        if err:
            res.errors.append(f"{label}: {err} — пропущен.")
            return
        if current.qtype != "match" and not current.gen:
            norm = [o.strip().lower() for o in current.options]
            if len(set(norm)) != len(norm):
                res.warnings.append(f"{label}: повторяющиеся варианты ответа.")
        res.questions.append(current)

    for tag, content, line_no in tokens:
        if tag == "topic":
            flush(); current = None
            topic = content.split("\n")[0].strip()
            context = ""
        elif tag == "context":
            flush(); current = None
            context = content
        elif tag == "endcontext":
            flush(); current = None
            context = ""
        elif tag in QTAGS:
            flush()
            current = ParsedQuestion(text=content, options=[], topic=topic, line_no=line_no,
                                     qtype=QTAGS[tag], context=context)
        elif current is None:
            res.warnings.append(f"Строка {line_no}: <{tag}> без вопроса — проигнорирован.")
        elif tag in ("variant", "variant+"):
            if current.qtype == "match":
                res.warnings.append(f"Строка {line_no}: в задании на соответствие используйте <pair>.")
                continue
            current.options.append(content)
            current.correct.append(tag == "variant+")
            if tag == "variant+":
                current._marked = True
        elif tag == "pair":
            if current.qtype != "match":
                res.warnings.append(f"Строка {line_no}: <pair> только для <match> — проигнорирован.")
                continue
            if PAIR_SEP not in content:
                res.errors.append(f"Строка {line_no}: в <pair> нет разделителя {PAIR_SEP}.")
                continue
            left, right = content.split(PAIR_SEP, 1)
            current.pairs.append((left.strip(), right.strip()))
        elif tag == "solution":
            current.solution = content
        elif tag == "vars":
            current.gen = content
    flush()

    seen = {}
    for q in res.questions:
        if q.gen:
            continue
        key = re.sub(r"\s+", " ", q.text.lower())
        if key in seen:
            res.warnings.append(f"Строка {q.line_no}: вопрос дублирует вопрос на строке {seen[key]}.")
        else:
            seen[key] = q.line_no
    return res


def decode_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def docx_to_text(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:  # вопросы иногда оформляют в таблице — собираем и ячейки
        for row in table.rows:
            for cell in row.cells:
                parts.append(cell.text)
    return "\n".join(parts)


def parse_file(filename: str, data: bytes) -> ParseResult:
    name = filename.lower()
    if name.endswith(".docx"):
        try:
            text = docx_to_text(data)
        except Exception as e:  # повреждённый файл
            r = ParseResult()
            r.errors.append(f"Не удалось прочитать .docx: {e}")
            return r
    elif name.endswith((".doc", ".pdf", ".rtf", ".odt", ".xlsx", ".xls")):
        r = ParseResult()
        r.errors.append("Поддерживаются только .txt и .docx. Пересохраните файл в Word как .docx.")
        return r
    else:
        text = decode_bytes(data)
    return parse_text(text)


def question_to_text(q) -> str:
    """Один вопрос из базы — в формат банка (для выгрузки и редактирования)."""
    out = []
    tag = {"single": "question", "multi": "multi", "match": "match"}.get(getattr(q, "qtype", "single") or "single")
    out.append(f"<{tag}>{q.text}")
    if q.gen:
        out.append(f"<vars>{q.gen}")
    if tag == "match":
        for o in sorted(q.options, key=lambda o: (not o.text, o.id or 0)):
            out.append(f"<pair>{o.text} {PAIR_SEP} {o.match}".replace("<pair> ", "<pair>"))
    elif tag == "multi":
        out.extend(f"<variant{'+' if o.is_correct else ''}>{o.text}" for o in sorted(q.options, key=lambda o: o.id or 0))
    else:
        out.extend(f"<variant>{o.text}" for o in sorted(q.options, key=lambda o: (not o.is_correct, o.id or 0)))
    if q.solution:
        out.append(f"<solution>{q.solution}")
    return "\n".join(out)


def export_bank(questions) -> str:
    """Обратная выгрузка банка в тот же формат."""
    out, topic, ctx = [], None, None
    for q in questions:
        if q.topic and q.topic != topic:
            if ctx:
                out.append("<endcontext>")
                ctx = None
            out.append(f"<topic>{q.topic}")
            topic = q.topic
        qctx = q.context.text if getattr(q, "context", None) else None
        if qctx != ctx:
            if ctx:
                out.append("<endcontext>")
            if qctx:
                out.append(f"<context>{qctx}")
            ctx = qctx
        out.append(question_to_text(q))
        out.append("")
    if ctx:
        out.append("<endcontext>")
    return "\n".join(out)
