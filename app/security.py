import hashlib
import hmac
import secrets

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .database import get_db
from .models import User

_ITER = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _ITER)
    return f"pbkdf2_sha256${_ITER}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, digest = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iters))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, AttributeError):
        return False


def generate_password(n: int = 6) -> str:
    """Короткий пароль без похожих символов (0/O, 1/l) — удобно раздавать на листочках."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(n))


class AuthRedirect(Exception):
    def __init__(self, url: str = "/login"):
        self.url = url


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if not user or not user.is_active:
        request.session.clear()
        raise AuthRedirect("/login")
    request.state.user = user
    from .progress import practice_banks  # для пункта меню «Тренажёр»
    request.state.has_practice = bool(practice_banks(db, user)) if not user.is_teacher else False
    from . import ai  # показывать ли кнопку «Спросить ИИ»
    request.state.ai_on = ai.enabled(db) if user.is_teacher else ai.students_enabled(db)
    return user


def teacher_required(user: User = Depends(current_user)) -> User:
    if not user.is_teacher:
        raise AuthRedirect("/")
    return user


def student_required(user: User = Depends(current_user)) -> User:
    if user.is_teacher:
        raise AuthRedirect("/admin")
    return user


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        request.session["csrf"] = tok
    return tok


async def check_csrf(request: Request) -> None:
    """Проверка CSRF-токена для всех POST-форм."""
    if request.method != "POST":
        return
    form = await request.form()
    if not secrets.compare_digest(str(form.get("csrf", "")), request.session.get("csrf", "") or "-"):
        raise HTTPException(400, "Сессия устарела. Вернитесь назад и обновите страницу.")
