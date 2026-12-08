"""ИИ-помощник: вопросы по заданию (ученик, преподаватель), генерация заданий, настройки ИИ."""
import json
import random

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import ai
from .. import progress as P
from .. import services as S
from .. import settings_store as ST
from ..database import get_db
from ..items import LETTERS, build_view, instantiate
from ..models import Attempt, AttemptItem, Bank, PracticeItem, Question, User
from ..parser import parse_text, question_to_text
from ..security import current_user, teacher_required
from ..web import flash, redirect, render

router = APIRouter()


# ───────────────────────────── вопрос по заданию ─────────────────────────────

def _legacy_view(it: AttemptItem) -> dict:
    """Старые попытки (без снимка задания): собрать те же данные, что и build_view."""
    q = it.question
    return {"type": "single", "text": q.text, "context": q.context.text if q.context else "",
            "solution": q.solution or "", "answered": it.answered,
            "options": [{"k": str(o.id), "t": o.text, "c": bool(o.is_correct), "sel": o.id == it.selected_option_id,
                         "letter": LETTERS[i]} for i, o in enumerate(it.ordered_options)]}


def _active_attempt(db: Session, user: User) -> bool:
    """Идёт ли у ученика тест прямо сейчас (тогда ИИ недоступен)."""
    for a in db.scalars(select(Attempt).where(Attempt.user_id == user.id, Attempt.status == "in_progress")):
        S.expire_if_needed(db, a)
        if a.status == "in_progress":
            return True
    return False


def _task_for(db: Session, user: User, kind: str, oid: int) -> tuple[dict, bool]:
    """(данные задания, можно ли раскрывать ответ). Проверяет права; при отказе — AIError/HTTPException."""
    if kind == "question":
        if not user.is_teacher:
            raise HTTPException(404, "Задание не найдено.")
        q = db.get(Question, oid)
        if not q:
            raise HTTPException(404, "Задание не найдено.")
        p = instantiate(q, random.Random(oid), shuffle=False)
        return build_view(p, None, None, False), True

    if not user.is_teacher:
        if not ai.students_enabled(db):
            raise ai.AIError("ИИ-помощник для учеников выключен.")
        if _active_attempt(db, user):
            raise ai.AIError("Во время теста ИИ-помощник недоступен. Завершите тест.")

    if kind == "practice":
        pi = db.get(PracticeItem, oid)
        if not pi or pi.user_id != user.id or not P.can_practice(db, user, pi.bank_id):
            raise HTTPException(404, "Задание не найдено.")
        answered = pi.answered_at is not None
        if not answered and not ST.get(db, "ai_hints"):
            raise ai.AIError("Спросить ИИ можно после ответа на задание.")
        return pi.view, answered

    if kind == "attempt":
        it = db.get(AttemptItem, oid)
        if not it:
            raise HTTPException(404, "Задание не найдено.")
        att = it.attempt
        if not user.is_teacher:
            if att.user_id != user.id or att.status != "finished" or not (att.test.show_review or att.test.is_training):
                raise HTTPException(404, "Задание не найдено.")
        return (it.view if it.payload else _legacy_view(it)), True

    raise HTTPException(400, "Неизвестный тип задания.")


@router.post("/ai/ask")
def ask(request: Request, kind: str = Form(...), oid: int = Form(...), q: str = Form(...),
        history: str = Form("[]"), user: User = Depends(current_user), db: Session = Depends(get_db)):
    q = q.strip()
    if not q:
        return JSONResponse({"error": "Напишите вопрос."}, status_code=400)
    try:
        view, reveal = _task_for(db, user, kind, oid)
        try:
            hist = json.loads(history)
            hist = hist if isinstance(hist, list) else []
        except ValueError:
            hist = []
        cfg = ai.config(db)
        if not cfg["key"]:
            raise ai.AIError("ИИ-помощник не настроен: преподаватель должен указать API-ключ в «Настройках».")
        ai.take_quota(db, user)
        msgs = ai.tutor_messages(ai.task_text(view, reveal), q, hist, reveal, user.is_teacher)
        answer = ai.chat(cfg, msgs, temperature=0.5, max_tokens=1500)
    except ai.AIError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"answer": answer, "hint_mode": not reveal})


# ───────────────────────────── генерация заданий ─────────────────────────────

def _gen_page(request: Request, db: Session, bank: Bank, form: dict, result: str = "", res=None):
    topics = sorted({qq.topic for qq in bank.questions if qq.topic})
    return render(request, "admin/ai_generate.html", bank=bank, topics=topics, form=form, result=result, res=res,
                  ai_ready=ai.enabled(db), levels=ai.LEVELS)


@router.get("/admin/banks/{bid}/ai", response_class=HTMLResponse, dependencies=[Depends(teacher_required)])
def generate_page(bid: int, request: Request, topic: str = "", db: Session = Depends(get_db)):
    bank = db.get(Bank, bid)
    if not bank:
        raise HTTPException(404, "Банк не найден.")
    return _gen_page(request, db, bank, {"topic": topic, "level": "medium", "count": 5, "kind": "single",
                                         "lang": "ru", "notes": ""})


@router.post("/admin/banks/{bid}/ai", response_class=HTMLResponse, dependencies=[Depends(teacher_required)])
def generate(bid: int, request: Request, topic: str = Form(...), level: str = Form("medium"),
             count: int = Form(5), kind: str = Form("single"), lang: str = Form("ru"), notes: str = Form(""),
             db: Session = Depends(get_db)):
    bank = db.get(Bank, bid)
    if not bank:
        raise HTTPException(404, "Банк не найден.")
    count = max(1, min(count, 15))
    topic = topic.strip()[:200]
    form = {"topic": topic, "level": level, "count": count, "kind": kind, "lang": lang, "notes": notes}
    if not topic:
        flash(request, "Укажите тему.", "err")
        return _gen_page(request, db, bank, form)
    same = [qq for qq in bank.questions if qq.topic == topic] or list(bank.questions)
    samples = [qq for qq in same if not qq.gen and (qq.qtype or "single") == (kind if kind != "mix" else "single")] \
        or [qq for qq in same if not qq.gen]
    examples = "\n\n".join(question_to_text(qq) for qq in random.sample(samples, min(2, len(samples))))
    existing = [" ".join(qq.text.split())[:120] for qq in bank.questions if qq.topic == topic][:40]
    try:
        text = ai.chat(ai.config(db), ai.generate_messages(bank.title, topic, level, count, kind, lang, notes,
                                                           examples, existing),
                       temperature=1.0, max_tokens=8000, timeout=240)
    except ai.AIError as e:
        flash(request, str(e), "err")
        return _gen_page(request, db, bank, form)
    text = f"<topic>{topic}\n" + ai.clean_generated(text)
    return _gen_page(request, db, bank, form, result=text, res=parse_text(text))


# ───────────────────────────── настройки ─────────────────────────────

@router.post("/admin/settings/ai", dependencies=[Depends(teacher_required)])
def settings_ai(request: Request, ai_key: str = Form(""), ai_key_clear: str = Form(""), ai_model: str = Form(""),
                ai_base_url: str = Form(""), ai_students: str = Form(""), ai_hints: str = Form(""),
                ai_daily_limit: str = Form("20"), action: str = Form("save"), db: Session = Depends(get_db)):
    if ai_key_clear:
        ST.put(db, "ai_key", "")
    elif ai_key.strip():
        ST.put(db, "ai_key", ai_key.strip()[:300])
    ST.put(db, "ai_model", ai_model.strip()[:100])
    ST.put(db, "ai_base_url", ai_base_url.strip()[:200])
    ST.put(db, "ai_students", "1" if ai_students else "")
    ST.put(db, "ai_hints", "1" if ai_hints else "")
    ST.put(db, "ai_daily_limit", str(max(0, int(ai_daily_limit))) if ai_daily_limit.strip().isdigit() else "20")
    db.commit()
    if action != "test":
        flash(request, "Настройки ИИ сохранены.")
        return redirect("/admin/settings#ai")
    cfg = ai.config(db)
    try:
        models = ai.list_models(cfg)
        reply = ai.chat(cfg, [{"role": "user", "content": "Ответь одним словом: сколько будет 2+2?"}],
                        temperature=0, max_tokens=20, timeout=60)
        flash(request, f"Подключение работает: модель «{cfg['model']}» ответила «{reply[:40]}». "
                       f"Доступные модели: {', '.join(models) or '—'}.")
    except ai.AIError as e:
        extra = ""
        try:  # ключ рабочий, но модель не подошла — подскажем доступные имена
            if "ключ" in str(e) or "средства" in str(e) or "связи" in str(e):
                raise ai.AIError("")
            models = ai.list_models(cfg)
            if models:
                extra = f" Доступные с этим ключом модели: {', '.join(models)} — впишите одну в поле «Модель»."
        except ai.AIError:
            pass
        flash(request, f"Проверка не прошла: {e}{extra}", "err")
    return redirect("/admin/settings#ai")
