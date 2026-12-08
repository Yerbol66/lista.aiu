"""Кабинет преподавателя: банки вопросов, тесты, студенты, результаты."""
import io
from collections import Counter
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session
from urllib.parse import quote

from .. import services as S
from ..database import get_db
from ..grading import SCALE, letter
from ..models import Attempt, AttemptItem, Bank, Context, Option, PracticeItem, Question, Test, User
from ..parser import export_bank, parse_file, parse_text, question_to_text
from ..security import generate_password, hash_password, teacher_required
from ..translit import login_base
from ..web import flash, redirect, render

router = APIRouter(prefix="/admin", dependencies=[Depends(teacher_required)])


def _get(db: Session, model, oid: int):
    obj = db.get(model, oid)
    if not obj:
        raise HTTPException(404, "Объект не найден.")
    return obj


# ───────────────────────────── Главная ─────────────────────────────

@router.get("", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    live = db.scalars(select(Attempt).where(Attempt.status == "in_progress")
                      .order_by(Attempt.started_at.desc())).all()
    for a in list(live):
        S.expire_if_needed(db, a)
    live = [a for a in live if a.status == "in_progress"]
    stats = {
        "banks": db.scalar(select(func.count(Bank.id))),
        "questions": db.scalar(select(func.count(Question.id))),
        "tests": db.scalar(select(func.count(Test.id))),
        "active": db.scalar(select(func.count(Test.id)).where(Test.is_active.is_(True))),
        "students": db.scalar(select(func.count(User.id)).where(User.role == "student")),
        "attempts": db.scalar(select(func.count(Attempt.id)).where(Attempt.status == "finished")),
    }
    recent = db.scalars(select(Attempt).where(Attempt.status == "finished")
                        .order_by(Attempt.finished_at.desc()).limit(10)).all()
    return render(request, "admin/dashboard.html", live=live, stats=stats, recent=recent,
                  seconds_left=S.seconds_left, pending=S.pending_device_request)


# ───────────────────────────── Банки вопросов ─────────────────────────────

@router.get("/banks", response_class=HTMLResponse)
def banks(request: Request, db: Session = Depends(get_db)):
    rows = db.execute(
        select(Bank, func.count(Question.id)).outerjoin(Question).group_by(Bank.id).order_by(Bank.title)
    ).all()
    return render(request, "admin/banks.html", rows=rows)


@router.post("/banks")
def bank_create(request: Request, title: str = Form(...), description: str = Form(""),
                db: Session = Depends(get_db)):
    b = Bank(title=title.strip() or "Без названия", description=description.strip())
    db.add(b)
    db.commit()
    flash(request, f"Банк «{b.title}» создан. Загрузите в него вопросы.")
    return redirect(f"/admin/banks/{b.id}")


@router.get("/banks/{bid}", response_class=HTMLResponse)
def bank_view(bid: int, request: Request, topic: str | None = None, q: str = "",
              db: Session = Depends(get_db)):
    bank = _get(db, Bank, bid)
    stmt = select(Question).where(Question.bank_id == bid)
    if topic is not None:
        stmt = stmt.where(Question.topic == topic)
    if q.strip():
        stmt = stmt.where(Question.text.ilike(f"%{q.strip()}%"))
    questions = db.scalars(stmt.order_by(Question.order_no)).all()
    return render(request, "admin/bank.html", bank=bank, questions=questions,
                  topics=S.bank_topics(db, bid), topic=topic, q=q, ent=S.ent_stats(db, bid))


@router.post("/banks/{bid}/practice")
def bank_practice(bid: int, request: Request, practice: str = Form(""), practice_groups: str = Form(""),
                  db: Session = Depends(get_db)):
    bank = _get(db, Bank, bid)
    bank.practice = bool(practice)
    bank.practice_groups = ",".join(g.strip() for g in practice_groups.split(",") if g.strip())
    db.commit()
    flash(request, "Тренажёр " + ("открыт" if bank.practice else "закрыт") + " для этого банка.")
    return redirect(f"/admin/banks/{bid}")


@router.post("/banks/{bid}/edit")
def bank_edit(bid: int, request: Request, title: str = Form(...), description: str = Form(""),
              db: Session = Depends(get_db)):
    bank = _get(db, Bank, bid)
    bank.title, bank.description = title.strip() or bank.title, description.strip()
    db.commit()
    flash(request, "Сохранено.")
    return redirect(f"/admin/banks/{bid}")


@router.post("/banks/{bid}/delete")
def bank_delete(bid: int, request: Request, db: Session = Depends(get_db)):
    bank = _get(db, Bank, bid)
    db.delete(bank)
    db.commit()
    flash(request, f"Банк «{bank.title}» удалён вместе с тестами и результатами.", "warn")
    return redirect("/admin/banks")


def _apply_parsed(qq: Question, pq, contexts: dict, bid: int) -> None:
    """Заполняет вопрос из разобранного текста (тип, варианты, контекст, разбор, параметры)."""
    qq.text, qq.qtype, qq.solution, qq.gen = pq.text, pq.qtype, pq.solution, pq.gen
    if pq.context:
        if pq.context not in contexts:
            contexts[pq.context] = Context(bank_id=bid, text=pq.context)
        qq.context = contexts[pq.context]
    else:
        qq.context = None
    if pq.qtype == "match":
        qq.options = [Option(text=left, match=right, is_correct=bool(left)) for left, right in pq.pairs]
    else:
        qq.options = [Option(text=o, is_correct=c) for o, c in zip(pq.options, pq.correct)]


def _question_from_parsed(pq, bid: int, order_no: int, default_topic: str, contexts: dict) -> Question:
    qq = Question(bank_id=bid, order_no=order_no, topic=pq.topic or default_topic)
    _apply_parsed(qq, pq, contexts, bid)
    return qq


def _bank_has_attempts(db: Session, bid: int) -> bool:
    return bool(db.scalar(select(func.count(Attempt.id)).join(Test).where(Test.bank_id == bid)))


@router.post("/banks/{bid}/import", response_class=HTMLResponse)
async def bank_import(bid: int, request: Request, file: UploadFile | None = File(None), text: str = Form(""),
                      default_topic: str = Form(""), mode: str = Form("append"),
                      dry_run: str = Form(""), db: Session = Depends(get_db)):
    bank = _get(db, Bank, bid)
    if file is not None and file.filename:
        res = parse_file(file.filename, await file.read())
        source = file.filename
    elif text.strip():
        res, source = parse_text(text), "текст из формы"
    else:
        flash(request, "Выберите файл или вставьте текст.", "err")
        return redirect(f"/admin/banks/{bid}")

    imported = 0
    if res.questions and not dry_run:
        if mode == "replace":
            if _bank_has_attempts(db, bid):
                flash(request, "Нельзя заменить вопросы: по тестам этого банка уже есть попытки. "
                               "Создайте новый банк или используйте режим «добавить».", "err")
                return redirect(f"/admin/banks/{bid}")
            for qq in list(bank.questions):
                db.delete(qq)
            db.flush()
            for c in db.scalars(select(Context).where(Context.bank_id == bid)):
                db.delete(c)
            db.flush()
        start = (db.scalar(select(func.max(Question.order_no)).where(Question.bank_id == bid)) or 0) + 1
        contexts: dict[str, Context] = {}
        for i, pq in enumerate(res.questions):
            db.add(_question_from_parsed(pq, bid, start + i, default_topic.strip(), contexts))
        db.commit()
        imported = len(res.questions)
    return render(request, "admin/import_report.html", bank=bank, res=res, imported=imported,
                  source=source, dry_run=bool(dry_run))


@router.get("/banks/{bid}/export.txt")
def bank_export(bid: int, db: Session = Depends(get_db)):
    bank = _get(db, Bank, bid)
    fname = quote(f"{bank.title}.txt")
    return PlainTextResponse(export_bank(bank.questions), headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{fname}"})


@router.get("/questions/{qid}", response_class=HTMLResponse)
def question_edit_page(qid: int, request: Request, db: Session = Depends(get_db)):
    qq = _get(db, Question, qid)
    used = db.scalar(select(func.count(AttemptItem.id)).where(AttemptItem.question_id == qid))
    sample = None
    if not qq.legacy:
        try:
            from ..items import build_view, instantiate
            sample = build_view(instantiate(qq), None, None, False)
        except Exception as e:  # генератор с ошибкой
            sample = {"error": str(e)}
    return render(request, "admin/question_edit.html", q=qq, used=used, src=question_to_text(qq), sample=sample)


@router.post("/questions/{qid}/source")
def question_edit_source(qid: int, request: Request, src: str = Form(...), topic: str = Form(""),
                         db: Session = Depends(get_db)):
    """Правка вопроса в формате банка — для любых типов, в том числе с параметрами."""
    qq = _get(db, Question, qid)
    res = parse_text(src)
    if res.errors or len(res.questions) != 1:
        flash(request, "; ".join(res.errors) or "Должен быть ровно один вопрос (<question>, <multi> или <match>).", "err")
        return redirect(f"/admin/questions/{qid}")
    pq = res.questions[0]
    if qq.legacy and pq.qtype == "single" and not pq.gen and db.scalar(
            select(func.count(AttemptItem.id)).where(AttemptItem.question_id == qid, AttemptItem.payload.is_(None))):
        # старые попытки ссылаются на варианты — правка вариантов только через обычную форму
        flash(request, "Этот вопрос уже был в попытках — исправьте его в обычной форме ниже.", "err")
        return redirect(f"/admin/questions/{qid}")
    ctx = {qq.context.text: qq.context} if qq.context else {}
    for o in list(qq.options):
        db.delete(o)
    db.flush()
    _apply_parsed(qq, pq, ctx, qq.bank_id)
    qq.topic = topic.strip() or pq.topic or qq.topic
    db.commit()
    flash(request, "Вопрос сохранён.")
    return redirect(f"/admin/banks/{qq.bank_id}#q{qq.id}")


@router.post("/questions/{qid}")
async def question_edit(qid: int, request: Request, db: Session = Depends(get_db)):
    qq = _get(db, Question, qid)
    form = await request.form()
    text = str(form.get("text", "")).strip()
    correct = str(form.get("correct", ""))
    if not text:
        flash(request, "Текст вопроса не может быть пустым.", "err")
        return redirect(f"/admin/questions/{qid}")
    # existing options: opt_<id>; new: new_<n>
    keep = []
    for o in list(qq.options):
        val = str(form.get(f"opt_{o.id}", "")).strip()
        if val:
            o.text = val
            o.is_correct = correct == f"opt_{o.id}"
            keep.append(o)
        else:
            qq.options.remove(o)
    for k in range(3):
        val = str(form.get(f"new_{k}", "")).strip()
        if val:
            o = Option(text=val, is_correct=correct == f"new_{k}")
            qq.options.append(o)
            keep.append(o)
    if len(keep) < 2 or sum(o.is_correct for o in keep) != 1:
        db.rollback()
        flash(request, "Нужно минимум два варианта и ровно один отмеченный правильный.", "err")
        return redirect(f"/admin/questions/{qid}")
    qq.text = text
    qq.topic = str(form.get("topic", "")).strip()
    db.commit()
    S.recalc_attempts_for_question(db, qq)
    flash(request, "Вопрос сохранён. Результаты прошлых попыток пересчитаны.")
    return redirect(f"/admin/banks/{qq.bank_id}#q{qq.id}")


@router.post("/questions/{qid}/delete")
def question_delete(qid: int, request: Request, db: Session = Depends(get_db)):
    qq = _get(db, Question, qid)
    bid = qq.bank_id
    if db.scalar(select(func.count(AttemptItem.id)).where(AttemptItem.question_id == qid)):
        flash(request, "Вопрос уже встречался в попытках студентов — удалить его нельзя, "
                       "но можно исправить текст или правильный ответ.", "err")
        return redirect(f"/admin/questions/{qid}")
    db.delete(qq)
    db.commit()
    flash(request, "Вопрос удалён.", "warn")
    return redirect(f"/admin/banks/{bid}")


# ───────────────────────────── Тесты ─────────────────────────────

@router.get("/tests", response_class=HTMLResponse)
def tests(request: Request, db: Session = Depends(get_db)):
    items = db.scalars(select(Test).order_by(Test.created_at.desc())).all()
    counts = dict(db.execute(select(Attempt.test_id, func.count(Attempt.id)).group_by(Attempt.test_id)).all())
    return render(request, "admin/tests.html", tests=items, counts=counts,
                  pools={t.id: len(S.pool(db, t)) for t in items})


def _groups(db: Session) -> list[str]:
    return [g for g in db.scalars(select(User.group_name).where(User.role == "student")
                                  .distinct().order_by(User.group_name)) if g]


def _test_form(request, db, test, bank_id=None):
    banks_ = db.scalars(select(Bank).order_by(Bank.title)).all()
    if not banks_:
        flash(request, "Сначала создайте банк вопросов.", "warn")
        return redirect("/admin/banks")
    topics = {b.id: S.bank_topics(db, b.id) for b in banks_}
    by_group: dict[str, list[User]] = {}
    for u in db.scalars(select(User).where(User.role == "student", User.is_active.is_(True))
                        .order_by(User.group_name, User.full_name)):
        by_group.setdefault(u.group_name or "(без группы)", []).append(u)
    chosen = {u.id for u in test.students} if test else set()
    return render(request, "admin/test_form.html", test=test, banks=banks_, topics=topics,
                  groups=_groups(db), bank_id=bank_id, by_group=by_group, chosen=chosen)


@router.get("/tests/new", response_class=HTMLResponse)
def test_new(request: Request, bank: int | None = None, db: Session = Depends(get_db)):
    return _test_form(request, db, None, bank)


@router.get("/tests/{tid}/edit", response_class=HTMLResponse)
def test_edit_page(tid: int, request: Request, db: Session = Depends(get_db)):
    return _test_form(request, db, _get(db, Test, tid))


def _apply_test_form(t: Test, form, db: Session) -> str | None:
    def num(name, default, lo=0, hi=100000):
        try:
            return max(lo, min(hi, int(form.get(name, default))))
        except (TypeError, ValueError):
            return default
    t.title = str(form.get("title", "")).strip() or "Тест"
    t.bank_id = num("bank_id", t.bank_id or 0)
    t.mode = "training" if form.get("mode") == "training" else "exam"
    t.topic = str(form.get("topic", ""))
    t.num_questions = num("num_questions", 20, 1)
    t.time_limit = num("time_limit", 0)
    t.max_attempts = num("max_attempts", 1)
    if form.get("access") == "students":
        ids = [int(x) for x in form.getlist("students") if str(x).isdigit()]
        if not ids:
            return "Отметьте хотя бы одного студента или выберите доступ «вся группа»."
        t.students = list(db.scalars(select(User).where(User.id.in_(ids), User.role == "student")))
        t.groups = ",".join(sorted({u.group_name for u in t.students if u.group_name}))
    else:
        t.students = []
        t.groups = ",".join(str(g).strip() for g in form.getlist("groups") if str(g).strip())
    t.access_code = str(form.get("access_code", "")).strip()
    t.show_review = bool(form.get("show_review"))
    t.shuffle_options = bool(form.get("shuffle_options"))
    t.is_active = bool(form.get("is_active"))
    mode = str(form.get("proctor_mode", "off"))
    t.proctor_mode = mode if mode in ("off", "log", "warn", "finish") else "off"
    t.proctor_limit = num("proctor_limit", 3, 1, 50)
    t.require_fullscreen = bool(form.get("require_fullscreen"))
    t.block_copy = bool(form.get("block_copy"))
    t.single_session = bool(form.get("single_session"))
    t.question_time = num("question_time", 0, 0, 3600)
    if 0 < t.question_time < 5:
        t.question_time = 5
    t.no_backtrack = bool(form.get("no_backtrack"))
    t.require_seb = bool(form.get("require_seb"))
    t.seb_config_key = str(form.get("seb_config_key", "")).strip()[:128]
    t.composition = "ent" if form.get("composition") == "ent" else ""
    return None


@router.post("/tests/new")
async def test_create(request: Request, db: Session = Depends(get_db)):
    t = Test()
    err = _apply_test_form(t, await request.form(), db)
    _get(db, Bank, t.bank_id)
    if err:
        flash(request, err, "err")
        return redirect("/admin/tests/new")
    db.add(t)
    db.commit()
    flash(request, f"Тест «{t.title}» создан." + ("" if t.is_active else " Он пока закрыт для студентов."))
    return redirect("/admin/tests")


@router.post("/tests/{tid}/edit")
async def test_update(tid: int, request: Request, db: Session = Depends(get_db)):
    t = _get(db, Test, tid)
    err = _apply_test_form(t, await request.form(), db)
    if err:
        db.rollback()
        flash(request, err, "err")
        return redirect(f"/admin/tests/{tid}/edit")
    db.commit()
    flash(request, "Настройки теста сохранены.")
    return redirect("/admin/tests")


@router.post("/tests/{tid}/toggle")
def test_toggle(tid: int, request: Request, db: Session = Depends(get_db)):
    t = _get(db, Test, tid)
    t.is_active = not t.is_active
    db.commit()
    flash(request, f"Тест «{t.title}» {'открыт' if t.is_active else 'закрыт'}.")
    return redirect(request.headers.get("referer") or "/admin/tests")


@router.post("/tests/{tid}/delete")
def test_delete(tid: int, request: Request, db: Session = Depends(get_db)):
    t = _get(db, Test, tid)
    db.delete(t)
    db.commit()
    flash(request, f"Тест «{t.title}» и его результаты удалены.", "warn")
    return redirect("/admin/tests")


# ───────────────────────────── Результаты ─────────────────────────────

def _results(db: Session, t: Test, group: str):
    stmt = select(Attempt).join(User).where(Attempt.test_id == t.id)
    if group:
        stmt = stmt.where(User.group_name == group)
    atts = db.scalars(stmt.order_by(User.group_name, User.full_name, Attempt.started_at)).all()
    for a in atts:
        S.expire_if_needed(db, a)
    return atts


@router.get("/tests/{tid}/results", response_class=HTMLResponse)
def results(tid: int, request: Request, group: str = "", best: int = 0, db: Session = Depends(get_db)):
    t = _get(db, Test, tid)
    atts = _results(db, t, group)
    if best:  # только лучшая попытка каждого студента
        top: dict[int, Attempt] = {}
        for a in atts:
            if a.status == "finished" and (a.user_id not in top or a.percent > top[a.user_id].percent):
                top[a.user_id] = a
        atts = [a for a in atts if top.get(a.user_id) is a]
    done = [a for a in atts if a.status == "finished"]
    letters = Counter(letter(a.percent)[0] for a in done)
    summary = {
        "count": len(done),
        "avg": round(sum(a.percent for a in done) / len(done), 1) if done else 0,
        "passed": sum(1 for a in done if a.percent >= 50),
        "letters": [(ltr, letters.get(ltr, 0)) for _, ltr, _, _ in SCALE],
    }
    # анализ вопросов: доля верных ответов
    ids = [a.id for a in done]
    analysis = []
    if ids:
        rows = db.execute(
            select(AttemptItem.question_id, func.count(AttemptItem.id),
                   func.sum(case((AttemptItem.is_correct.is_(True), 1), else_=0)))
            .where(AttemptItem.attempt_id.in_(ids)).group_by(AttemptItem.question_id)
        ).all()
        qs = {q.id: q for q in db.scalars(select(Question).where(Question.id.in_([r[0] for r in rows])))}
        analysis = sorted(
            ({"q": qs[qid], "shown": n, "correct": int(c or 0), "pct": round(100 * (c or 0) / n)}
             for qid, n, c in rows if qid in qs),
            key=lambda r: r["pct"],
        )
    groups = sorted({a.user.group_name for a in t.attempts if a.user.group_name})
    return render(request, "admin/results.html", test=t, atts=atts, summary=summary, analysis=analysis,
                  groups=groups, group=group, best=best)


@router.get("/tests/{tid}/results.xlsx")
def results_xlsx(tid: int, group: str = "", db: Session = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    t = _get(db, Test, tid)
    atts = _results(db, t, group)
    wb = Workbook()
    ws = wb.active
    ws.title = "Результаты"
    ws.append([t.title])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([f"Банк: {t.bank.title}" + (f" · тема: {t.topic}" if t.topic else "")
               + (f" · группа: {group}" if group else "") + f" · выгружено {datetime.now():%d.%m.%Y %H:%M}"])
    ws.append([])
    head = ["№", "ФИО", "Группа", "Логин", "Начало", "Окончание", "Длит., мин", "Верно", "Всего", "%",
            "Оценка", "GPA", "Статус", "Нарушения", "IP"]
    ws.append(head)
    for c in ws[4]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E79")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for n, a in enumerate(atts, 1):
        ltr, gpa, _ = letter(a.percent)
        fin = a.status == "finished"
        dur = round((a.finished_at - a.started_at).total_seconds() / 60, 1) if a.finished_at else None
        ws.append([n, a.user.full_name, a.user.group_name, a.user.login, a.started_at, a.finished_at, dur,
                   a.score if fin else None, a.total, a.percent if fin else None,
                   ltr if fin else "", gpa if fin else None, "завершён" if fin else "в процессе",
                   a.violations if t.proctored else None, a.client_ip])
    for row in ws.iter_rows(min_row=5, min_col=5, max_col=6):
        for c in row:
            c.number_format = "DD.MM.YYYY HH:MM"
    for i, w in enumerate([5, 34, 12, 16, 17, 17, 10, 8, 8, 8, 8, 7, 12, 11, 15], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:{get_column_letter(len(head))}{max(4, ws.max_row)}"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = quote(f"Результаты — {t.title}{' — ' + group if group else ''}.xlsx")
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"})


@router.get("/attempts/{aid}", response_class=HTMLResponse)
def attempt_view(aid: int, request: Request, db: Session = Depends(get_db)):
    att = _get(db, Attempt, aid)
    S.expire_if_needed(db, att)
    return render(request, "admin/attempt.html", att=att, pending=S.pending_device_request(att))


@router.post("/attempts/{aid}/finish")
def attempt_force_finish(aid: int, request: Request, db: Session = Depends(get_db)):
    att = _get(db, Attempt, aid)
    S.finish_attempt(db, att, "forced")
    flash(request, f"Попытка {att.user.full_name} завершена принудительно.", "warn")
    return redirect(request.headers.get("referer") or f"/admin/tests/{att.test_id}/results")


@router.post("/attempts/{aid}/reset-device")
def attempt_reset_device(aid: int, request: Request, db: Session = Depends(get_db)):
    att = _get(db, Attempt, aid)
    S.reset_device(db, att)
    flash(request, f"{att.user.full_name} может продолжить тест на новом устройстве — пусть обновит страницу.")
    return redirect(request.headers.get("referer") or f"/admin/attempts/{aid}")


@router.post("/attempts/{aid}/delete")
def attempt_delete(aid: int, request: Request, db: Session = Depends(get_db)):
    att = _get(db, Attempt, aid)
    tid, name = att.test_id, att.user.full_name
    db.delete(att)
    db.commit()
    flash(request, f"Попытка {name} аннулирована — студент может пройти тест заново.", "warn")
    return redirect(f"/admin/tests/{tid}/results")


# ───────────────────────────── Пользователи ─────────────────────────────

def _unique_login(db: Session, base: str, taken: set[str]) -> str:
    login, n = base, 1
    while login in taken or db.scalar(select(User.id).where(User.login == login)):
        n += 1
        login = f"{base}{n}"
    taken.add(login)
    return login


@router.get("/users", response_class=HTMLResponse)
def users(request: Request, group: str = "", db: Session = Depends(get_db)):
    stmt = select(User).order_by(User.role.desc(), User.group_name, User.full_name)
    if group:
        stmt = stmt.where(User.group_name == group)
    return render(request, "admin/users.html", users=db.scalars(stmt).all(), groups=_groups(db), group=group)


@router.post("/users", response_class=HTMLResponse)
def user_create(request: Request, full_name: str = Form(...), group_name: str = Form(""), login: str = Form(""),
                password: str = Form(""), role: str = Form("student"), db: Session = Depends(get_db)):
    full_name = full_name.strip()
    if not full_name:
        flash(request, "Укажите ФИО.", "err")
        return redirect("/admin/users")
    lg = login.strip().lower()
    if lg and db.scalar(select(User.id).where(User.login == lg)):
        flash(request, f"Логин «{lg}» уже занят.", "err")
        return redirect("/admin/users")
    lg = lg or _unique_login(db, login_base(full_name), set())
    pw = password.strip() or generate_password()
    u = User(login=lg, full_name=full_name, group_name=group_name.strip(),
             role="teacher" if role == "teacher" else "student", password_hash=hash_password(pw))
    db.add(u)
    db.commit()
    return render(request, "admin/credentials.html", creds=[(u, pw)], title="Пользователь создан")


@router.post("/users/import", response_class=HTMLResponse)
def users_import(request: Request, lines: str = Form(...), default_group: str = Form(""),
                 db: Session = Depends(get_db)):
    """Строки: «ФИО» или «ФИО;группа» или «ФИО;группа;логин;пароль» (разделитель ; или таб)."""
    creds, errors, taken = [], [], set()
    for n, raw in enumerate(lines.splitlines(), 1):
        raw = raw.strip()
        if not raw:
            continue
        parts = [p.strip() for p in (raw.split("\t") if "\t" in raw else raw.split(";"))]
        parts += [""] * (4 - len(parts))
        fio, grp, lg, pw = parts[:4]
        if not fio:
            errors.append(f"Строка {n}: пустое ФИО.")
            continue
        lg = lg.lower()
        if lg and (lg in taken or db.scalar(select(User.id).where(User.login == lg))):
            errors.append(f"Строка {n}: логин «{lg}» уже занят — пропущено.")
            continue
        if lg:
            taken.add(lg)
        lg = lg or _unique_login(db, login_base(fio), taken)
        pw = pw or generate_password()
        u = User(login=lg, full_name=fio, group_name=grp or default_group.strip(), role="student",
                 password_hash=hash_password(pw))
        db.add(u)
        creds.append((u, pw))
    db.commit()
    return render(request, "admin/credentials.html", creds=creds, errors=errors,
                  title=f"Добавлено студентов: {len(creds)}")


@router.post("/users/{uid}/reset", response_class=HTMLResponse)
def user_reset(uid: int, request: Request, db: Session = Depends(get_db)):
    u = _get(db, User, uid)
    pw = generate_password()
    u.password_hash = hash_password(pw)
    db.commit()
    return render(request, "admin/credentials.html", creds=[(u, pw)], title="Пароль сброшен")


@router.post("/users/reset-group", response_class=HTMLResponse)
def users_reset_group(request: Request, group: str = Form(...), db: Session = Depends(get_db)):
    """Новые пароли всей группе — для печати карточек перед экзаменом."""
    us = db.scalars(select(User).where(User.role == "student", User.group_name == group)
                    .order_by(User.full_name)).all()
    creds = []
    for u in us:
        pw = generate_password()
        u.password_hash = hash_password(pw)
        creds.append((u, pw))
    db.commit()
    return render(request, "admin/credentials.html", creds=creds, title=f"Новые пароли группы {group}")


@router.post("/users/{uid}/edit")
def user_edit(uid: int, request: Request, full_name: str = Form(...), group_name: str = Form(""),
              db: Session = Depends(get_db)):
    u = _get(db, User, uid)
    u.full_name, u.group_name = full_name.strip() or u.full_name, group_name.strip()
    db.commit()
    flash(request, "Данные пользователя сохранены.")
    return redirect(request.headers.get("referer") or "/admin/users")


@router.post("/users/{uid}/toggle")
def user_toggle(uid: int, request: Request, me: User = Depends(teacher_required), db: Session = Depends(get_db)):
    u = _get(db, User, uid)
    if u.id == me.id:
        flash(request, "Нельзя заблокировать самого себя.", "err")
    else:
        u.is_active = not u.is_active
        db.commit()
        flash(request, f"{u.full_name}: {'разблокирован' if u.is_active else 'заблокирован'}.")
    return redirect(request.headers.get("referer") or "/admin/users")


@router.post("/users/{uid}/delete")
def user_delete(uid: int, request: Request, me: User = Depends(teacher_required), db: Session = Depends(get_db)):
    u = _get(db, User, uid)
    if u.id == me.id:
        flash(request, "Нельзя удалить самого себя.", "err")
        return redirect("/admin/users")
    db.delete(u)
    db.commit()
    flash(request, f"Пользователь {u.full_name} и его попытки удалены.", "warn")
    return redirect("/admin/users")


# ───────────────────────────── Прогресс учеников ─────────────────────────────

@router.get("/progress", response_class=HTMLResponse)
def progress_list(request: Request, group: str = "", db: Session = Depends(get_db)):
    from .. import progress as P
    stmt = select(User).where(User.role == "student").order_by(User.group_name, User.full_name)
    if group:
        stmt = stmt.where(User.group_name == group)
    rows = []
    for u in db.scalars(stmt):
        ov = P.overview(db, u)
        mocks = P.mock_history(db, u)
        weak = None
        for b in P.practice_banks(db, u):
            for r in P.recommendations(P.topic_stats(db, u, b), 1):
                if r["acc"] is not None:
                    weak = f'{r["topic"]} ({r["acc"]}%)'
        rows.append({"u": u, "ov": ov, "mocks": mocks, "weak": weak,
                     "best": max((a.score for a in mocks), default=None), "lastmock": mocks[-1].score if mocks else None})
    return render(request, "admin/progress.html", rows=rows, groups=_groups(db), group=group)


@router.get("/progress/{uid}", response_class=HTMLResponse)
def progress_student(uid: int, request: Request, me: User = Depends(teacher_required), db: Session = Depends(get_db)):
    from .practice import progress_page
    return progress_page(request, db, _get(db, User, uid), me)


# ───────────────────────────── Настройки ─────────────────────────────

@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db)):
    from .. import settings_store as ST
    from .. import ai as AI
    cfg = AI.config(db)
    aiset = {"key_masked": AI.mask_key(cfg["key"]), "key_from_env": cfg["key_from_env"],
             "model_set": ST.get(db, "ai_model"), "base_set": ST.get(db, "ai_base_url"),
             "default_model": AI.DEFAULT_MODEL, "default_base": AI.DEFAULT_BASE_URL,
             "students": ST.get(db, "ai_students"), "hints": ST.get(db, "ai_hints"),
             "limit": ST.get(db, "ai_daily_limit")}
    return render(request, "admin/settings.html", reg_open=ST.get(db, "reg_open"), reg_code=ST.get(db, "reg_code"),
                  reg_group=ST.get(db, "reg_group"), ai=aiset)


@router.post("/settings")
def settings_save(request: Request, reg_open: str = Form(""), reg_code: str = Form(""), reg_group: str = Form("ЕНТ"),
                  db: Session = Depends(get_db)):
    from .. import settings_store as ST
    ST.put(db, "reg_open", "1" if reg_open else "")
    ST.put(db, "reg_code", reg_code.strip()[:64])
    ST.put(db, "reg_group", (reg_group.strip() or "ЕНТ")[:40])
    db.commit()
    flash(request, "Настройки сохранены.")
    return redirect("/admin/settings")
