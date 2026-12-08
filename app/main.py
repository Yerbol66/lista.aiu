from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import __version__
from .config import ADMIN_LOGIN, ADMIN_PASSWORD, APP_TITLE, BASE_DIR, SECRET_KEY
from .database import Base, SessionLocal, engine, get_db
from .migrate import migrate
from . import settings_store as ST
import re
from .models import User
from .routers import admin, ai as ai_router, practice, student
from .security import AuthRedirect, check_csrf, current_user, hash_password, verify_password
from .web import flash, redirect, render


def init_db() -> None:
    migrate(engine)  # новые столбцы в старой базе — до create_all
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if not db.scalar(select(User).where(User.role == "teacher")):
            db.add(User(login=ADMIN_LOGIN, full_name="Преподаватель", role="teacher",
                        password_hash=hash_password(ADMIN_PASSWORD)))
            db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title=APP_TITLE, version=__version__, lifespan=lifespan,
              docs_url=None, redoc_url=None, dependencies=[Depends(check_csrf)])
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, session_cookie="lista_session",
                   max_age=12 * 3600, same_site="lax")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.include_router(admin.router)
app.include_router(student.router)
app.include_router(practice.router)
app.include_router(ai_router.router)


@app.exception_handler(AuthRedirect)
async def _auth_redirect(request: Request, exc: AuthRedirect):
    return redirect(exc.url)


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException):
    return render(request, "message.html", status_code=exc.status_code,
                  title=f"Ошибка {exc.status_code}", message=exc.detail)


@app.get("/", response_class=HTMLResponse)
def index(request: Request, db: Session = Depends(get_db)):
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if not user:
        return redirect("/login")
    return redirect("/admin" if user.is_teacher else "/home")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    return render(request, "login.html", reg_open=bool(ST.get(db, "reg_open")))


LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request, db: Session = Depends(get_db)):
    if not ST.get(db, "reg_open"):
        return render(request, "message.html", status_code=403, title="Регистрация закрыта",
                      message="Самостоятельная регистрация сейчас закрыта. Обратитесь к преподавателю.")
    return render(request, "register.html", need_code=bool(ST.get(db, "reg_code")), form={})


@app.post("/register", response_class=HTMLResponse)
def register(request: Request, full_name: str = Form(...), grade: str = Form(""), login: str = Form(...),
             password: str = Form(...), password2: str = Form(...), code: str = Form(""), consent: str = Form(""),
             db: Session = Depends(get_db)):
    if not ST.get(db, "reg_open"):
        return redirect("/register")
    form = {"full_name": full_name, "grade": grade, "login": login}
    lg = login.strip().lower()
    err = None
    if len(full_name.split()) < 2:
        err = "Укажите фамилию и имя."
    elif not LOGIN_RE.match(lg):
        err = "Логин: 3–32 символа, латинские буквы, цифры, точка, дефис или подчёркивание."
    elif db.scalar(select(User.id).where(User.login == lg)):
        err = "Такой логин уже занят — выберите другой."
    elif len(password) < 6:
        err = "Пароль должен быть не короче 6 символов."
    elif password != password2:
        err = "Пароли не совпадают."
    elif ST.get(db, "reg_code") and code.strip() != ST.get(db, "reg_code"):
        err = "Неверный код приглашения. Спросите его у преподавателя."
    elif not consent:
        err = "Нужно подтвердить согласие на обработку данных."
    if err:
        flash(request, err, "err")
        return render(request, "register.html", need_code=bool(ST.get(db, "reg_code")), form=form)
    grp = ST.get(db, "reg_group") or "ЕНТ"
    if grade in ("9", "10", "11"):
        grp = f"{grp}-{grade}"
    u = User(login=lg, full_name=" ".join(full_name.split())[:200], group_name=grp, role="student",
             password_hash=hash_password(password))
    db.add(u)
    db.commit()
    request.session.clear()
    request.session["uid"] = u.id
    flash(request, f"Добро пожаловать, {u.full_name.split()[1] if len(u.full_name.split()) > 1 else u.full_name}! Ваш логин: {u.login}.")
    return redirect("/practice")


@app.post("/login")
def login(request: Request, login: str = Form(...), password: str = Form(...),
          db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.login == login.strip().lower()))
    if not user or not user.is_active or not verify_password(password, user.password_hash):
        flash(request, "Неверный логин или пароль.", "err")
        return redirect("/login")
    request.session.clear()
    request.session["uid"] = user.id
    return redirect("/")


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@app.get("/password", response_class=HTMLResponse)
def password_page(request: Request, user: User = Depends(current_user)):
    return render(request, "password.html")


@app.post("/password")
def password_change(request: Request, old: str = Form(...), new: str = Form(...), new2: str = Form(...),
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not verify_password(old, user.password_hash):
        flash(request, "Текущий пароль указан неверно.", "err")
    elif len(new) < 4:
        flash(request, "Новый пароль слишком короткий (минимум 4 символа).", "err")
    elif new != new2:
        flash(request, "Пароли не совпадают.", "err")
    else:
        user.password_hash = hash_password(new)
        db.commit()
        flash(request, "Пароль изменён.")
        return redirect("/")
    return redirect("/password")
