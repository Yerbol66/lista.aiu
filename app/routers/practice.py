"""Тренажёр по темам и страница прогресса ученика."""
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from .. import progress as P
from ..database import get_db
from ..models import PracticeItem, User
from ..security import current_user
from ..web import flash, redirect, render

router = APIRouter()


def _go_url(bank: int, topic: str, mode: str, skip: bool = False) -> str:
    q = {"bank": bank, "topic": topic, "mode": mode}
    if skip:
        q["skip"] = 1
    return "/practice/go?" + urlencode(q)


@router.get("/practice", response_class=HTMLResponse)
def practice_home(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    banks = P.practice_banks(db, user)
    data = []
    for b in banks:
        rows = P.topic_stats(db, user, b)
        data.append({"bank": b, "rows": rows, "rec": P.recommendations(rows),
                     "mistakes": sum(r["mistakes"] for r in rows)})
    return render(request, "practice/home.html", data=data, ov=P.overview(db, user), go=_go_url, ALL=P.ALL)


@router.get("/practice/go")
def practice_go(request: Request, bank: int, topic: str = P.ALL, mode: str = "topic", skip: int = 0,
                user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not P.can_practice(db, user, bank):
        raise HTTPException(404, "Тренажёр недоступен.")
    mode = mode if mode in ("topic", "mistakes") else "topic"
    pi = P.next_item(db, user, bank, topic, mode, skip_current=bool(skip))
    if not pi:
        flash(request, "Ошибок для повторения нет — отлично!" if mode == "mistakes"
              else "В этой теме пока нет заданий.", "ok" if mode == "mistakes" else "warn")
        return redirect("/practice")
    return redirect(f"/practice/item/{pi.id}")


def _own(db: Session, pid: int, user: User) -> PracticeItem:
    pi = db.get(PracticeItem, pid)
    if not pi or pi.user_id != user.id:
        raise HTTPException(404, "Задание не найдено.")
    return pi


@router.get("/practice/item/{pid}", response_class=HTMLResponse)
def practice_item(pid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    pi = _own(db, pid, user)
    bank = P.can_practice(db, user, pi.bank_id)
    if not bank:
        raise HTTPException(404, "Тренажёр недоступен.")
    rows = {r["topic"]: r for r in P.topic_stats(db, user, bank)}
    stat = rows.get(pi.topic) if pi.topic != P.ALL else None
    return render(request, "practice/item.html", pi=pi, v=pi.view, bank=bank, stat=stat, ALL=P.ALL,
                  next_url=_go_url(pi.bank_id, pi.topic, pi.mode),
                  skip_url=_go_url(pi.bank_id, pi.topic, pi.mode, True))


@router.post("/practice/item/{pid}")
async def practice_answer(pid: int, request: Request, user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    form = await request.form()
    pi = _own(db, pid, user)
    if not P.answer_item(db, pi, form) and pi.answered_at is None:
        flash(request, "Выберите ответ.", "warn")
    return redirect(f"/practice/item/{pid}")


@router.get("/progress", response_class=HTMLResponse)
def my_progress(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return progress_page(request, db, user, user)


def progress_page(request: Request, db: Session, who: User, viewer: User):
    banks = P.practice_banks(db, who)
    data = []
    for b in banks:
        rows = P.topic_stats(db, who, b)
        data.append({"bank": b, "rows": rows, "rec": P.recommendations(rows)})
    return render(request, "practice/progress.html", who=who, data=data, ov=P.overview(db, who),
                  mocks=P.mock_history(db, who), go=_go_url, ALL=P.ALL, self_view=who.id == viewer.id)
