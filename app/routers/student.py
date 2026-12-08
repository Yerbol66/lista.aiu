"""Кабинет студента: список тестов, прохождение, результаты."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import services as S
from ..progress import practice_banks
from ..database import get_db
from ..models import Attempt, AttemptEvent, Test, User
from ..security import student_required
from ..web import client_ip, flash, redirect, render

router = APIRouter()


def _own_attempt(db: Session, aid: int, user: User) -> Attempt:
    att = db.get(Attempt, aid)
    if not att or att.user_id != user.id:
        raise HTTPException(404, "Попытка не найдена.")
    return att


def _remember_token(request: Request, att: Attempt) -> None:
    tokens = dict(request.session.get("att", {}))
    tokens[str(att.id)] = att.session_token
    request.session["att"] = tokens


def _blocked(request: Request, title: str, message: str):
    return render(request, "message.html", status_code=403, title=title, message=message)


def _is_navigation(request: Request) -> bool:
    # обычный переход браузера (а не фоновый fetch плавной навигации)
    return request.headers.get("sec-fetch-mode", "navigate") == "navigate"


def _device_guard(request: Request, db: Session, att: Attempt):
    """None — можно продолжать; иначе страница с отказом (не SEB / другое устройство)."""
    if att.status == "in_progress":
        problem = S.seb_problem(request, att.test, _is_navigation(request))
        if problem:
            S.log_no_seb(db, att)
            return _blocked(request, "Нужен Safe Exam Browser", problem)
    if S.bind_device(db, att):
        _remember_token(request, att)
    if S.device_ok(db, att, request.session.get("att", {}).get(str(att.id))):
        return None
    return _blocked(request, "Тест открыт на другом устройстве",
                    "Эта попытка уже идёт в другом браузере или на другом компьютере. "
                    "Если вы сменили устройство, попросите преподавателя разрешить продолжение, "
                    "затем обновите страницу.")


@router.get("/home", response_class=HTMLResponse)
def home(request: Request, user: User = Depends(student_required), db: Session = Depends(get_db)):
    rows = []
    for t in S.visible_tests(db, user):
        mine = [a for a in t.attempts if a.user_id == user.id]
        done = [a for a in mine if a.status == "finished"]
        rows.append({
            "test": t,
            "used": len(mine),
            "best": max(done, key=lambda a: a.percent) if done else None,
            "open": next((a for a in mine if a.status == "in_progress"), None),
            "problem": S.access_problem(db, t, user),
            "pool": len(S.pool(db, t)),
            "seb": S.seb_problem(request, t, True),
        })
    history = db.scalars(
        select(Attempt).where(Attempt.user_id == user.id, Attempt.status == "finished")
        .order_by(Attempt.finished_at.desc()).limit(30)
    ).all()
    return render(request, "student/home.html", rows=rows, history=history)


def _resume_pos(db: Session, att: Attempt) -> int:
    if att.test.sequential:
        cur = S.current_item(db, att)
        return cur.position if cur else len(att.items)
    return next((i.position for i in att.items if not i.answered), 1)


@router.post("/tests/{tid}/start")
def start(tid: int, request: Request, code: str = Form(""), user: User = Depends(student_required),
          db: Session = Depends(get_db)):
    test = db.get(Test, tid)
    if not test:
        raise HTTPException(404, "Тест не найден.")
    att = S.open_attempt(db, test, user)
    if att and not S.expire_if_needed(db, att):
        blocked = _device_guard(request, db, att)
        if blocked:
            return blocked
        db.add(AttemptEvent(attempt_id=att.id, kind="resume"))
        db.commit()
        return redirect(f"/attempt/{att.id}/q/{_resume_pos(db, att)}")
    problem = S.access_problem(db, test, user)
    if problem:
        flash(request, problem, "err")
        return redirect("/home")
    seb = S.seb_problem(request, test, True)
    if seb:
        flash(request, seb, "err")
        return redirect("/home")
    if test.access_code and code.strip() != test.access_code:
        flash(request, "Неверный код доступа. Спросите его у преподавателя.", "err")
        return redirect("/home")
    att = S.start_attempt(db, test, user, client_ip(request))
    _remember_token(request, att)
    return redirect(f"/attempt/{att.id}/q/1")


@router.get("/attempt/{aid}/q/{pos}", response_class=HTMLResponse)
def question(aid: int, pos: int, request: Request, user: User = Depends(student_required),
             db: Session = Depends(get_db)):
    att = _own_attempt(db, aid, user)
    if S.expire_if_needed(db, att):
        flash(request, "Время вышло — тест завершён автоматически.", "warn")
    if att.status == "finished":
        return redirect(f"/attempt/{aid}/result")
    blocked = _device_guard(request, db, att)
    if blocked:
        return blocked
    if att.test.sequential:
        cur = S.current_item(db, att)
        if cur is None:
            return redirect(f"/attempt/{aid}/confirm")
        if cur.position != pos:
            return redirect(f"/attempt/{aid}/q/{cur.position}")
        S.show_item(db, cur)
        item = cur
    else:
        pos = max(1, min(pos, len(att.items)))
        item = att.items[pos - 1]
    return render(request, "student/question.html", att=att, item=item, pos=item.position,
                  seconds_left=S.seconds_left(att), q_seconds_left=S.q_seconds_left(att, item))


@router.post("/attempt/{aid}/q/{pos}")
async def answer(aid: int, pos: int, request: Request, option: int | None = Form(None), go: str = Form("next"),
                 user: User = Depends(student_required), db: Session = Depends(get_db)):
    form = await request.form()
    att = _own_attempt(db, aid, user)
    if S.expire_if_needed(db, att) or att.status == "finished":
        flash(request, "Время вышло — тест завершён. Последний ответ мог не сохраниться.", "warn")
        return redirect(f"/attempt/{aid}/result")
    blocked = _device_guard(request, db, att)
    if blocked:
        return blocked
    n = len(att.items)
    pos = max(1, min(pos, n))
    item = att.items[pos - 1]
    seq = att.test.sequential
    if seq:
        cur = S.current_item(db, att)
        if cur is None or cur.position != pos:  # ответ на уже закрытый/просроченный вопрос не принимается
            if go == "qtimeout" or (cur and cur.position > pos):
                flash(request, "Время на вопрос истекло — ответ не засчитан.", "warn")
            return redirect(f"/attempt/{aid}/q/{cur.position}" if cur else f"/attempt/{aid}/confirm")
    if item.payload:
        S.save_payload_answer(db, att, item, form)
    elif option is not None:
        S.save_answer(db, att, item, option)

    if go == "timeout" and (S.seconds_left(att) or 0) <= 3:
        S.finish_attempt(db, att, "timeout")
        flash(request, "Время вышло — тест завершён автоматически.", "warn")
        return redirect(f"/attempt/{aid}/result")
    if att.test.is_training and go == "check":
        return redirect(f"/attempt/{aid}/q/{pos}")
    if go == "finish":
        return redirect(f"/attempt/{aid}/confirm")
    if seq:  # без возврата: вопрос закрывается, переходим к следующему незакрытому
        if go == "qtimeout" and not item.answered:
            db.add(AttemptEvent(attempt_id=att.id, kind="q_timeout", question_pos=pos))
        S.lock_item(db, item)
        nxt = S.current_item(db, att)
        return redirect(f"/attempt/{aid}/q/{nxt.position}" if nxt else f"/attempt/{aid}/confirm")
    if go == "prev":
        return redirect(f"/attempt/{aid}/q/{max(1, pos - 1)}")
    if go.isdigit():
        return redirect(f"/attempt/{aid}/q/{int(go)}")
    # next: к следующему вопросу, после последнего — к подтверждению
    return redirect(f"/attempt/{aid}/q/{pos + 1}" if pos < n else f"/attempt/{aid}/confirm")


@router.get("/attempt/{aid}/confirm", response_class=HTMLResponse)
def confirm(aid: int, request: Request, user: User = Depends(student_required), db: Session = Depends(get_db)):
    att = _own_attempt(db, aid, user)
    if S.expire_if_needed(db, att) or att.status == "finished":
        return redirect(f"/attempt/{aid}/result")
    blocked = _device_guard(request, db, att)
    if blocked:
        return blocked
    cur = S.current_item(db, att) if att.test.sequential else None
    missing = [i.position for i in att.items if not i.answered]
    return render(request, "student/confirm.html", att=att, missing=missing, cur=cur,
                  seconds_left=S.seconds_left(att))


@router.post("/attempt/{aid}/finish")
def finish(aid: int, request: Request, user: User = Depends(student_required), db: Session = Depends(get_db)):
    att = _own_attempt(db, aid, user)
    if att.status == "in_progress":
        blocked = _device_guard(request, db, att)
        if blocked:
            return blocked
    S.finish_attempt(db, att, "finish")
    return redirect(f"/attempt/{aid}/result")


@router.post("/attempt/{aid}/event")
def event(aid: int, request: Request, kind: str = Form(...), duration: int = Form(0), pos: int = Form(0),
          user: User = Depends(student_required), db: Session = Depends(get_db)):
    """События контроля из браузера: уход со страницы, выход из полноэкранного режима и т.п."""
    att = _own_attempt(db, aid, user)
    S.expire_if_needed(db, att)
    token = request.session.get("att", {}).get(str(att.id))
    if S.binds_device(att.test) and att.session_token and token != att.session_token:
        return JSONResponse({"blocked": True}, status_code=403)
    return JSONResponse(S.record_event(db, att, kind, duration, pos or None))


@router.get("/seb-quit", response_class=HTMLResponse)
def seb_quit(request: Request):
    """Адрес выхода для Safe Exam Browser (Quit URL в его конфигурации)."""
    return render(request, "message.html", title="Тест завершён", message="Можно закрыть Safe Exam Browser.")


@router.get("/attempt/{aid}/result", response_class=HTMLResponse)
def result(aid: int, request: Request, user: User = Depends(student_required), db: Session = Depends(get_db)):
    att = _own_attempt(db, aid, user)
    S.expire_if_needed(db, att)
    if att.status != "finished":
        return redirect(f"/attempt/{aid}/q/1")
    review = att.test.show_review or att.test.is_training
    return render(request, "student/result.html", att=att, review=review, topics=S.topic_breakdown(att.items),
                  has_practice=bool(practice_banks(db, user)))
