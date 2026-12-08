"""Общие помощники для HTML-страниц: шаблоны, flash-сообщения, редиректы."""
from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from .config import APP_TITLE, BASE_DIR, ORG_NAME
from .grading import letter
from .security import csrf_token

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals.update(APP_TITLE=APP_TITLE, ORG_NAME=ORG_NAME, letter=letter)


def _fmt_dt(v, fmt="%d.%m.%Y %H:%M"):
    return v.strftime(fmt) if v else "—"


def _fmt_dur(att):
    if not att.finished_at:
        return "—"
    s = int((att.finished_at - att.started_at).total_seconds())
    return f"{s // 60}:{s % 60:02d}"


templates.env.filters["dt"] = _fmt_dt
templates.env.filters["dur"] = _fmt_dur


def flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session.setdefault("flash", []).append([kind, msg])


def render(request: Request, name: str, status_code: int = 200, **ctx):
    ctx.setdefault("user", getattr(request.state, "user", None))
    ctx.setdefault("has_practice", getattr(request.state, "has_practice", False))
    ctx.setdefault("ai_on", getattr(request.state, "ai_on", False))
    ctx["csrf"] = csrf_token(request)
    ctx["flashes"] = request.session.pop("flash", [])
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def client_ip(request: Request) -> str:
    # через туннель Cloudflare реальный адрес студента приходит в заголовке
    for h in ("cf-connecting-ip", "x-forwarded-for"):
        v = request.headers.get(h)
        if v:
            return v.split(",")[0].strip()[:64]
    return request.client.host if request.client else ""
