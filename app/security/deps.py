"""Dependencias de autorización. El rol se valida siempre en el servidor."""

from fastapi import HTTPException, Request, status

from app.models import User


class LoginRequired(Exception):
    """Se traduce a redirección al login (o HX-Redirect para HTMX) en main.py."""


def current_user(request: Request) -> User:
    user = getattr(request.state, "user", None)
    if user is None or not user.is_active:
        raise LoginRequired()
    return user


def optional_user(request: Request) -> User | None:
    """Rutas de lectura pública: el visitante anónimo ve todo; si hay sesión, se personaliza
    (favoritas, lecturas, tema)."""
    user = getattr(request.state, "user", None)
    return user if user is not None and user.is_active else None


def require_admin(request: Request) -> User:
    user = current_user(request)
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Solo administradores")
    return user
