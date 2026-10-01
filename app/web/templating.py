"""Configuración de Jinja2 (autoescape activo) y helpers de plantilla."""

from datetime import datetime
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from app.models import utcnow
from app.settings import BASE_DIR, get_settings

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "web" / "templates"))
# Jinja2Templates activa autoescape para .html; lo forzamos explícitamente igualmente.
templates.env.autoescape = True


def relative_time(value: datetime | None) -> str:
    if value is None:
        return ""
    delta = utcnow() - value
    seconds = int(delta.total_seconds())
    if seconds < 0:
        return "ahora"
    if seconds < 60:
        return "hace segundos"
    minutes = seconds // 60
    if minutes < 60:
        return f"hace {minutes} min"
    hours = minutes // 60
    if hours < 24:
        return f"hace {hours} h"
    days = hours // 24
    if days < 30:
        return f"hace {days} d" if days > 1 else "hace 1 día"
    return value.strftime("%Y-%m-%d")


def safe_href(url: str | None) -> str:
    """Solo deja pasar http/https; cualquier otro esquema se neutraliza."""
    if not url:
        return "#"
    scheme = urlsplit(url).scheme.lower()
    return url if scheme in ("http", "https") else "#"


def theme_class(request: Request) -> str:
    user = getattr(request.state, "user", None)
    return "dark" if user is not None and user.theme == "dark" else ""


def csrf_input(request: Request) -> Markup:
    token = getattr(request.state, "csrf_token", "") or ""
    return Markup('<input type="hidden" name="csrf_token" value="{}">').format(token)


templates.env.filters["reltime"] = relative_time
templates.env.filters["safe_href"] = safe_href
templates.env.globals["csrf_input"] = csrf_input
templates.env.globals["theme_class"] = theme_class
templates.env.globals["settings"] = get_settings()


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = {"user": getattr(request.state, "user", None)}
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
