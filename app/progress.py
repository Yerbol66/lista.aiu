"""Тренажёр и прогресс ученика: подбор следующего задания, статистика по темам, рекомендации."""
from __future__ import annotations

import json
import random
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import items as I
from .models import Attempt, AttemptItem, Bank, PracticeItem, Question, Test, User, now

ALL = "__all__"          # все темы вперемешку
RECENT = 20              # точность считаем по последним N ответам в теме
NO_TOPIC = "Без темы"


def practice_banks(db: Session, user: User) -> list[Bank]:
    banks = db.scalars(select(Bank).where(Bank.practice.is_(True)).order_by(Bank.title)).all()
    return [b for b in banks if user.is_teacher or not b.practice_group_list or user.group_name in b.practice_group_list]


def can_practice(db: Session, user: User, bank_id: int) -> Bank | None:
    return next((b for b in practice_banks(db, user) if b.id == bank_id), None)


# ───────────── история ответов (тренажёр + завершённые тесты) ─────────────

def _history(db: Session, user: User, bank_id: int | None = None) -> list[tuple]:
    """[(дата, question_id, topic, points, max_points, источник)] по возрастанию даты."""
    out = []
    q = select(PracticeItem).where(PracticeItem.user_id == user.id, PracticeItem.answered_at.is_not(None))
    if bank_id:
        q = q.where(PracticeItem.bank_id == bank_id)
    for p in db.scalars(q):
        out.append((p.answered_at, p.question_id, p.question.topic or NO_TOPIC, p.points, p.max_points, "practice", p.question.bank_id))
    q2 = (select(AttemptItem).join(Attempt).join(Test)
          .where(Attempt.user_id == user.id, Attempt.status == "finished"))
    if bank_id:
        q2 = q2.where(Test.bank_id == bank_id)
    for it in db.scalars(q2):
        ts = it.answered_at or it.attempt.finished_at
        out.append((ts, it.question_id, it.question.topic or NO_TOPIC, it.points, it.max_points, "test", it.question.bank_id))
    out.sort(key=lambda r: r[0] or now())
    return out


def last_result_by_question(db: Session, user: User, bank_id: int) -> dict[int, tuple]:
    last = {}
    for ts, qid, _t, p, m, _s, _b in _history(db, user, bank_id):
        last[qid] = (ts, p, m)
    return last


def mistakes(db: Session, user: User, bank_id: int, topic: str = ALL) -> list[int]:
    """Тетрадь ошибок: вопросы, последний ответ на которые был неполным (в тренажёре или тесте)."""
    qs = {q.id: q for q in db.scalars(select(Question).where(Question.bank_id == bank_id))}
    out = []
    for qid, (_ts, p, m) in last_result_by_question(db, user, bank_id).items():
        q = qs.get(qid)
        if q and p < m and (topic == ALL or (q.topic or NO_TOPIC) == topic):
            out.append(qid)
    return out


# ───────────── подбор следующего задания ─────────────

def pick_question(db: Session, user: User, bank_id: int, topic: str, mode: str, exclude: int | None = None):
    stmt = select(Question).where(Question.bank_id == bank_id)
    qs = list(db.scalars(stmt))
    if topic != ALL:
        qs = [q for q in qs if (q.topic or NO_TOPIC) == topic]
    if mode == "mistakes":
        ids = set(mistakes(db, user, bank_id, topic))
        qs = [q for q in qs if q.id in ids]
    if not qs:
        return None
    if len(qs) > 1 and exclude:
        qs = [q for q in qs if q.id != exclude] or qs
    last = last_result_by_question(db, user, bank_id)
    rng = random.Random()

    def priority(q):
        if q.id not in last:
            return (0, rng.random())                       # ещё не решал
        ts, p, m = last[q.id]
        if p < m:
            return (1, rng.random())                       # последний раз ошибся
        if q.gen:
            return (2, rng.random())                       # с параметрами — всегда новые числа
        return (3, ts.timestamp() if ts else 0)            # давно решённые — раньше

    return min(qs, key=priority)


def open_item(db: Session, user: User, bank_id: int, topic: str, mode: str) -> PracticeItem | None:
    return db.scalar(select(PracticeItem).where(
        PracticeItem.user_id == user.id, PracticeItem.bank_id == bank_id, PracticeItem.topic == topic,
        PracticeItem.mode == mode, PracticeItem.answered_at.is_(None)).order_by(PracticeItem.id.desc()))


def next_item(db: Session, user: User, bank_id: int, topic: str, mode: str, skip_current: bool = False):
    cur = open_item(db, user, bank_id, topic, mode)
    exclude = None
    if cur and not skip_current:
        return cur
    if cur:  # «пропустить» — убрать незаконченное задание без оценки
        exclude = cur.question_id
        db.delete(cur)
        db.flush()
    else:
        prev = db.scalar(select(PracticeItem).where(
            PracticeItem.user_id == user.id, PracticeItem.bank_id == bank_id, PracticeItem.topic == topic)
            .order_by(PracticeItem.id.desc()))
        exclude = prev.question_id if prev else None
    q = pick_question(db, user, bank_id, topic, mode, exclude)
    if not q:
        db.commit()
        return None
    try:
        payload = I.instantiate(q)
    except Exception:  # ошибка генератора — пропускаем вопрос
        db.commit()
        return None
    pi = PracticeItem(user_id=user.id, question_id=q.id, bank_id=bank_id, topic=topic, mode=mode,
                      payload=json.dumps(payload, ensure_ascii=False), max_points=q.max_points)
    db.add(pi)
    db.commit()
    return pi


def answer_item(db: Session, pi: PracticeItem, form) -> bool:
    if pi.answered_at is not None:
        return False
    p = json.loads(pi.payload)
    resp = I.parse_response(p, form)
    if resp is None:
        return False
    pi.points, pi.max_points = I.grade(p, resp)
    pi.response = json.dumps(resp, ensure_ascii=False)
    pi.answered_at = now()
    db.commit()
    return True


# ───────────── статистика ─────────────

def level(n: int, acc: float | None) -> tuple[str, str]:
    """(подпись, css-класс) уровня владения темой."""
    if n < 3 or acc is None:
        return ("мало данных" if n else "не начата"), ""
    if acc >= 80 and n >= 8:
        return "хорошо", "ok"
    if acc >= 50:
        return "средне", "warn"
    return "слабо", "err"


def topic_stats(db: Session, user: User, bank: Bank) -> list[dict]:
    hist = [h for h in _history(db, user, bank.id)]
    by_topic: dict[str, list] = defaultdict(list)
    for ts, qid, topic, p, m, src, _b in hist:
        by_topic[topic].append((ts, qid, p, m))
    totals: dict[str, int] = defaultdict(int)
    for q in db.scalars(select(Question).where(Question.bank_id == bank.id)):
        totals[q.topic or NO_TOPIC] += 1
    order = []
    for q in db.scalars(select(Question).where(Question.bank_id == bank.id).order_by(Question.order_no)):
        t = q.topic or NO_TOPIC
        if t not in order:
            order.append(t)
    rows = []
    for t in order:
        h = by_topic.get(t, [])
        recent = h[-RECENT:]
        pts, mx = sum(r[2] for r in recent), sum(r[3] for r in recent)
        acc = round(100 * pts / mx) if mx else None
        lbl, cls = level(len(h), acc)
        rows.append({"topic": t, "total": totals[t], "solved": len({r[1] for r in h}), "answers": len(h),
                     "acc": acc, "level": lbl, "cls": cls, "last": h[-1][0] if h else None,
                     "mistakes": 0})
    mis = mistakes(db, user, bank.id)
    qtopic = {q.id: (q.topic or NO_TOPIC) for q in db.scalars(select(Question).where(Question.bank_id == bank.id))}
    for qid in mis:
        for r in rows:
            if r["topic"] == qtopic.get(qid):
                r["mistakes"] += 1
    return rows


def recommendations(rows: list[dict], limit: int = 3) -> list[dict]:
    started = [r for r in rows if r["acc"] is not None and r["answers"] >= 3]
    weak = sorted([r for r in started if r["acc"] < 80], key=lambda r: r["acc"])
    fresh = [r for r in rows if r["answers"] == 0]
    out = weak[:limit]
    out += fresh[: max(0, limit - len(out))]
    return out


def overview(db: Session, user: User) -> dict:
    hist = _history(db, user)
    week_ago = now() - timedelta(days=7)
    practice = [h for h in hist if h[5] == "practice"]
    days = sorted({h[0].date() for h in practice if h[0]})
    sd, d, streak = set(days), now().date(), 0
    if d not in sd:          # серия не прерывается, если сегодня ещё не занимался
        d -= timedelta(days=1)
    while d in sd:
        streak += 1
        d -= timedelta(days=1)
    pts = sum(h[3] for h in practice[-50:])
    mx = sum(h[4] for h in practice[-50:])
    return {
        "solved": len(practice),
        "week": sum(1 for h in practice if h[0] and h[0] >= week_ago),
        "acc": round(100 * pts / mx) if mx else None,
        "days": len(days),
        "streak": streak,
        "last": practice[-1][0] if practice else None,
    }


def mock_history(db: Session, user: User) -> list[Attempt]:
    """Завершённые пробные ЕНТ ученика по времени."""
    return list(db.scalars(select(Attempt).join(Test).where(
        Attempt.user_id == user.id, Attempt.status == "finished", Test.composition == "ent")
        .order_by(Attempt.finished_at)))
