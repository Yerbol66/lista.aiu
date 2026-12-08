"""Бизнес-логика попыток: выборка вопросов, приём ответов, завершение, таймер."""
import random
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import secrets

import json

from . import items as I
from .models import VIOLATION_KINDS, Attempt, AttemptEvent, AttemptItem, Option, Question, Test, User, now

GRACE_SECONDS = 5  # запас на сетевую задержку при автосдаче по таймеру


def bank_topics(db: Session, bank_id: int) -> list[tuple[str, int]]:
    rows = db.execute(
        select(Question.topic, func.count(Question.id))
        .where(Question.bank_id == bank_id)
        .group_by(Question.topic)
        .order_by(func.min(Question.order_no))
    ).all()
    return [(t or "", c) for t, c in rows]


def pool(db: Session, test: Test) -> list[int]:
    q = select(Question.id).where(Question.bank_id == test.bank_id)
    if test.topic and not test.is_ent:
        q = q.where(Question.topic == test.topic)
    return list(db.scalars(q))


# Состав пробного ЕНТ по профильной математике: 40 заданий, 50 баллов
ENT_PLAN = [("single", 25), ("context", 5), ("multi", 5), ("match", 5)]


def ent_selection(db: Session, test: Test, rng: random.Random) -> list[int]:
    qs = db.scalars(select(Question).where(Question.bank_id == test.bank_id)).all()
    singles = [q.id for q in qs if (q.qtype or "single") == "single" and q.context_id is None]
    multi = [q.id for q in qs if q.qtype == "multi"]
    match = [q.id for q in qs if q.qtype == "match"]
    groups: dict[int, list[int]] = {}
    for q in sorted(qs, key=lambda q: q.order_no):
        if q.context_id is not None and (q.qtype or "single") == "single":
            groups.setdefault(q.context_id, []).append(q.id)
    chosen: list[int] = []
    for kind, n in ENT_PLAN:
        if kind == "context":
            gl = list(groups.values())
            rng.shuffle(gl)
            got: list[int] = []
            for g in gl:
                if len(got) >= n:
                    break
                got.extend(g[: n - len(got)])
            chosen.extend(got)
        else:
            src = {"single": singles, "multi": multi, "match": match}[kind]
            chosen.extend(rng.sample(src, min(n, len(src))))
    return chosen


def ent_stats(db: Session, bank_id: int) -> dict:
    """Сколько заданий каждого типа есть в банке для пробного ЕНТ."""
    qs = db.scalars(select(Question).where(Question.bank_id == bank_id)).all()
    return {
        "single": sum(1 for q in qs if (q.qtype or "single") == "single" and q.context_id is None),
        "context": sum(1 for q in qs if (q.qtype or "single") == "single" and q.context_id is not None),
        "multi": sum(1 for q in qs if q.qtype == "multi"),
        "match": sum(1 for q in qs if q.qtype == "match"),
    }


def attempts_used(db: Session, test: Test, user: User) -> int:
    return db.scalar(
        select(func.count(Attempt.id)).where(Attempt.test_id == test.id, Attempt.user_id == user.id)
    ) or 0


def open_attempt(db: Session, test: Test, user: User) -> Attempt | None:
    return db.scalar(
        select(Attempt).where(
            Attempt.test_id == test.id, Attempt.user_id == user.id, Attempt.status == "in_progress"
        )
    )


def access_problem(db: Session, test: Test, user: User) -> str | None:
    """Причина, по которой студент не может начать тест, или None."""
    if not test.is_active:
        return "Тест закрыт преподавателем."
    if not test.allows(user):
        return "Тест вам не назначен."
    if test.max_attempts and attempts_used(db, test, user) >= test.max_attempts:
        return "Попытки исчерпаны."
    if not pool(db, test):
        return "В банке нет вопросов для этого теста."
    return None


def visible_tests(db: Session, user: User) -> list[Test]:
    tests = db.scalars(select(Test).where(Test.is_active.is_(True)).order_by(Test.created_at.desc())).all()
    return [t for t in tests if t.allows(user)]


def start_attempt(db: Session, test: Test, user: User, ip: str = "") -> Attempt:
    rng = random.Random()
    if test.is_ent:
        chosen = ent_selection(db, test, rng)
    else:
        ids = pool(db, test)
        chosen = rng.sample(ids, min(test.num_questions, len(ids)))
    started = now()
    att = Attempt(
        test_id=test.id,
        user_id=user.id,
        started_at=started,
        deadline=started + timedelta(minutes=test.time_limit) if test.time_limit else None,
        total=len(chosen),
        client_ip=ip,
        session_token=secrets.token_urlsafe(16),
    )
    db.add(att)
    db.flush()
    db.add(AttemptEvent(attempt_id=att.id, kind="start"))
    questions = {q.id: q for q in db.scalars(select(Question).where(Question.id.in_(chosen)))}
    for pos, qid in enumerate(chosen, start=1):
        q = questions[qid]
        if q.legacy:
            order = sorted(o.id for o in q.options)
            if test.shuffle_options:
                rng.shuffle(order)
            db.add(AttemptItem(attempt_id=att.id, position=pos, question_id=qid, max_points=1,
                               option_order=",".join(map(str, order))))
        else:
            payload = I.instantiate(q, rng, shuffle=test.shuffle_options)
            db.add(AttemptItem(attempt_id=att.id, position=pos, question_id=qid, option_order="",
                               payload=json.dumps(payload, ensure_ascii=False), max_points=q.max_points))
    att.total = sum(questions[q].max_points if not questions[q].legacy else 1 for q in chosen)
    db.commit()
    return att


def seconds_left(att: Attempt) -> int | None:
    if att.deadline is None:
        return None
    return max(0, int((att.deadline - now()).total_seconds()))


def is_expired(att: Attempt) -> bool:
    return att.deadline is not None and now() > att.deadline + timedelta(seconds=GRACE_SECONDS)


def finish_attempt(db: Session, att: Attempt, reason: str = "finish") -> Attempt:
    if att.status == "finished":
        return att
    db.add(AttemptEvent(attempt_id=att.id, kind=reason))
    att.score = sum(i.points for i in att.items)
    att.total = sum(i.max_points for i in att.items)
    t = now()
    att.finished_at = min(t, att.deadline) if att.deadline else t
    att.status = "finished"
    db.commit()
    return att


def expire_if_needed(db: Session, att: Attempt) -> bool:
    if att.status == "in_progress" and is_expired(att):
        finish_attempt(db, att, "timeout")
        return True
    return False


def save_answer(db: Session, att: Attempt, item: AttemptItem, option_id: int | None) -> bool:
    """Сохраняет ответ. В режиме обучения ответ фиксируется с первого раза."""
    if att.status != "in_progress" or item.attempt_id != att.id:
        return False
    if att.test.is_training and item.selected_option_id is not None:
        return False
    if item.locked or item_expired(att, item):
        return False
    valid = {o.id: o for o in item.question.options}
    if option_id is None or option_id not in valid:
        return False
    item.selected_option_id = option_id
    item.is_correct = valid[option_id].is_correct
    item.points = 1 if item.is_correct else 0
    item.answered_at = now()
    db.commit()
    return True


def save_payload_answer(db: Session, att: Attempt, item: AttemptItem, form) -> bool:
    """Ответ на задание нового типа (несколько ответов, соответствие, задача с параметрами)."""
    if att.status != "in_progress" or item.attempt_id != att.id or not item.payload:
        return False
    if att.test.is_training and item.response:
        return False
    if item.locked or item_expired(att, item):
        return False
    p = json.loads(item.payload)
    resp = I.parse_response(p, form)
    if resp is None:
        return False
    item.points, item.max_points = I.grade(p, resp)
    item.response = json.dumps(resp, ensure_ascii=False)
    item.is_correct = item.points == item.max_points
    item.answered_at = now()
    db.commit()
    return True


def recalc_attempts_for_question(db: Session, question: Question) -> None:
    """Пересчёт результатов после исправления правильного ответа в вопросе."""
    correct = {o.id for o in question.options if o.is_correct}
    items = db.scalars(select(AttemptItem).where(AttemptItem.question_id == question.id)).all()
    touched = set()
    for it in items:
        if it.payload:  # снимок нового типа не пересчитывается — ученик видел свою версию задания
            continue
        if it.selected_option_id is not None:
            it.is_correct = it.selected_option_id in correct
            it.points = 1 if it.is_correct else 0
            touched.add(it.attempt_id)
    db.flush()
    for aid in touched:
        att = db.get(Attempt, aid)
        if att.status == "finished":
            att.score = sum(i.points for i in att.items)
    db.commit()


# ───────────────────────────── Контроль (прокторинг) ─────────────────────────────

COPY_DEDUP_SECONDS = 15
CLOSED_MIN_SECONDS = 3


def _last_event(att: Attempt, kind: str | None = None) -> AttemptEvent | None:
    for e in reversed(att.events):
        if kind is None or e.kind == kind:
            return e
    return None


def record_event(db: Session, att: Attempt, kind: str, duration: int | None = None,
                 pos: int | None = None) -> dict:
    """Регистрирует событие из браузера студента. Возвращает состояние для клиента."""
    state = lambda: {"violations": att.violations, "limit": att.test.proctor_limit,
                     "mode": att.test.proctor_mode, "finished": att.status == "finished"}
    if att.status != "in_progress" or not att.test.proctored:
        return state()
    duration = max(0, min(int(duration or 0), 24 * 3600)) or None
    t = now()

    if kind == "back":  # возврат после ухода: дописываем длительность к последнему уходу
        last = _last_event(att, "away")
        if last and last.duration is None:
            last.duration = duration
            db.commit()
        return state()
    if kind == "copy":
        last = _last_event(att, "copy")
        if last and (t - last.ts).total_seconds() < COPY_DEDUP_SECONDS:
            return state()
    if kind == "load":  # полная загрузка страницы: если до этого страницу закрывали — это уход
        last = _last_event(att)
        if last and last.kind == "unload":
            gap = int((t - last.ts).total_seconds())
            if gap >= CLOSED_MIN_SECONDS:
                kind, duration = "closed", gap
            else:
                return state()
        else:
            return state()
    if kind not in {"away", "closed", "fullscreen_exit", "fullscreen_unsupported", "copy", "unload"}:
        return state()
    if kind == "fullscreen_unsupported" and _last_event(att, kind):
        return state()

    violation = kind in VIOLATION_KINDS
    db.add(AttemptEvent(attempt_id=att.id, kind=kind, duration=duration, question_pos=pos,
                        is_violation=violation, ts=t))
    if violation:
        att.violations += 1
    db.commit()
    if violation and att.test.proctor_mode == "finish" and att.violations >= att.test.proctor_limit:
        finish_attempt(db, att, "auto_finish")
    return state()


def device_ok(db: Session, att: Attempt, token: str | None) -> bool:
    """Проверка «одно устройство на попытку». Пустой токен в попытке — разрешение преподавателя
    продолжить на новом устройстве: первое обращение привязывает попытку к нему."""
    if not binds_device(att.test) or att.status != "in_progress":
        return True
    if not att.session_token:
        return False  # обработает bind_device
    if token == att.session_token:
        return True
    last = _last_event(att, "other_device")
    if not last or (now() - last.ts).total_seconds() > 60:
        db.add(AttemptEvent(attempt_id=att.id, kind="other_device"))
        db.commit()
    return False


def bind_device(db: Session, att: Attempt) -> str | None:
    """Если преподаватель сбросил привязку — привязать попытку к текущему устройству."""
    if binds_device(att.test) and att.status == "in_progress" and not att.session_token:
        att.session_token = secrets.token_urlsafe(16)
        db.commit()
        return att.session_token
    return None


def reset_device(db: Session, att: Attempt) -> None:
    att.session_token = ""
    db.add(AttemptEvent(attempt_id=att.id, kind="device_reset"))
    db.commit()


def pending_device_request(att: Attempt) -> bool:
    """Была попытка входа с другого устройства, которую преподаватель ещё не разрешил."""
    if not binds_device(att.test) or att.status != "in_progress":
        return False
    last_other = _last_event(att, "other_device")
    last_reset = _last_event(att, "device_reset")
    return bool(last_other and (not last_reset or last_reset.id < last_other.id))


# ───────────────────────────── Пошаговый режим и лимит на вопрос ─────────────────────────────

Q_GRACE_SECONDS = 3  # запас на сетевую задержку при автопереходе


def item_deadline(att: Attempt, item: AttemptItem):
    if not att.test.question_time or item.shown_at is None:
        return None
    return item.shown_at + timedelta(seconds=att.test.question_time)


def q_seconds_left(att: Attempt, item: AttemptItem) -> int | None:
    dl = item_deadline(att, item)
    if dl is None:
        return None
    left = int((dl - now()).total_seconds())
    if att.deadline is not None:  # не больше, чем осталось на весь тест
        left = min(left, int((att.deadline - now()).total_seconds()))
    return max(0, left)


def item_expired(att: Attempt, item: AttemptItem) -> bool:
    dl = item_deadline(att, item)
    return dl is not None and now() > dl + timedelta(seconds=Q_GRACE_SECONDS)


def current_item(db: Session, att: Attempt) -> AttemptItem | None:
    """Текущий вопрос в пошаговом режиме: первый незакрытый. Просроченные закрываются по пути."""
    changed = False
    cur = None
    for it in att.items:
        if it.locked:
            continue
        if item_expired(att, it):
            it.locked = True
            db.add(AttemptEvent(attempt_id=att.id, kind="q_timeout", question_pos=it.position))
            changed = True
            continue
        cur = it
        break
    if changed:
        db.commit()
    return cur


def show_item(db: Session, item: AttemptItem) -> None:
    if item.shown_at is None:
        item.shown_at = now()
        db.commit()


def lock_item(db: Session, item: AttemptItem) -> None:
    if not item.locked:
        item.locked = True
        db.commit()


# ───────────────────────────── Safe Exam Browser ─────────────────────────────

import hashlib
import re

SEB_UA = re.compile(r"\bSEB/\d")


def binds_device(test: Test) -> bool:
    """Попытка привязывается к устройству при «одно устройство» и всегда при SEB."""
    return test.single_session or test.require_seb


def _candidate_urls(request) -> list[str]:
    """Адрес, который видел SEB, может отличаться от адреса за туннелем/прокси — пробуем варианты."""
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    hosts = {h for h in (request.headers.get("x-forwarded-host"), request.headers.get("host"),
                         request.url.netloc) if h}
    urls = {str(request.url)}
    for h in hosts:
        for scheme in ("https", "http"):
            urls.add(f"{scheme}://{h}{path}")
    return list(urls)


def seb_problem(request, test: Test, navigation: bool) -> str | None:
    """None — доступ разрешён. navigation=True для обычных переходов (там SEB шлёт заголовок
    с хэшем Config Key); для фоновых запросов достаточно признака SEB в User-Agent."""
    if not test.require_seb:
        return None
    ua = request.headers.get("user-agent", "")
    h = (request.headers.get("x-safeexambrowser-configkeyhash") or "").strip().lower()
    if not (SEB_UA.search(ua) or h):
        return "Этот тест открывается только в Safe Exam Browser."
    key = test.seb_config_key.strip()
    if key and (h or navigation):
        if not h or not any(hashlib.sha256((u + key).encode()).hexdigest() == h for u in _candidate_urls(request)):
            return "Safe Exam Browser запущен с другой конфигурацией. Используйте файл конфигурации от преподавателя."
    return None


def log_no_seb(db: Session, att: Attempt) -> None:
    last = _last_event(att, "no_seb")
    if not last or (now() - last.ts).total_seconds() > 60:
        db.add(AttemptEvent(attempt_id=att.id, kind="no_seb"))
        db.commit()



def topic_breakdown(items) -> list[dict]:
    """Баллы по темам (для отчёта после теста), слабые темы — первыми."""
    acc: dict[str, list[int]] = {}
    for it in items:
        k = it.question.topic or "Без темы"
        cur = acc.setdefault(k, [0, 0])
        cur[0] += it.points
        cur[1] += it.max_points
    out = [{"name": k, "points": p, "max": m, "pct": round(100 * p / m) if m else 0} for k, (p, m) in acc.items()]
    return sorted(out, key=lambda t: (t["pct"], t["name"]))
