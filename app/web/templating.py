"""Configuración de Jinja2 (autoescape activo) y helpers de plantilla."""

from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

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


def minutes_label(value: int) -> str:
    if value % 60 == 0:
        hours = value // 60
        return f"{hours} h"
    return f"{value} min"


def until(value: datetime | None) -> str:
    """Tiempo hasta un instante futuro (próxima consulta de una fuente)."""
    if value is None:
        return "en la próxima vuelta"
    seconds = int((value - utcnow()).total_seconds())
    if seconds <= 60:
        return "en la próxima vuelta"
    minutes = seconds // 60
    if minutes < 60:
        return f"en {minutes} min"
    return f"en {minutes // 60} h {minutes % 60:02d} min"


def local_datetime(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(ZoneInfo(get_settings().display_timezone)).strftime("%d-%m-%Y %H:%M")


LABELS = {
    "type": {
        "news": "Noticia",
        "research": "Research",
        "official_alert": "Alerta oficial",
        "community": "Comunidad",
    },
    "region": {"global": "Global", "chile": "Chile", "latam": "LATAM", "es": "España"},
    "crit": {"critical": "Crítica", "high": "Alta", "normal": "Normal"},
    "lang": {"en": "Inglés", "es": "Español"},
    "state": {
        "unread": "No leídas",
        "favorites": "Favoritas",
        "read": "Leídas",
        "all": "Todas",
    },
}

templates.env.filters["reltime"] = relative_time
templates.env.filters["localdt"] = local_datetime
templates.env.filters["minutes"] = minutes_label
# Miles con punto (es-CL): 12.345
templates.env.filters["num"] = lambda v: f"{int(v or 0):,}".replace(",", ".")
templates.env.filters["fromiso"] = lambda v: datetime.fromisoformat(v) if v else None
templates.env.filters["until"] = until
templates.env.globals["LABELS"] = LABELS
templates.env.filters["safe_href"] = safe_href
templates.env.globals["csrf_input"] = csrf_input
templates.env.globals["theme_class"] = theme_class
templates.env.globals["settings"] = get_settings()


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = {"user": getattr(request.state, "user", None)}
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
