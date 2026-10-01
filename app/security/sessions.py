"""Sesiones server-side: el token viaja en una cookie HttpOnly y en BD solo se guarda su hash."""

import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import User, UserSession, utcnow
from app.settings import get_settings

# No se escribe last_seen_at en cada request para no saturar SQLite.
_TOUCH_INTERVAL = timedelta(seconds=60)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def create_session(
    db: Session,
    user: User,
    *,
    previous_token: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> tuple[str, UserSession]:
    """Crea una sesión nueva (rotación de ID) e invalida la previa si existía."""
    if previous_token:
        db.execute(delete(UserSession).where(UserSession.id == _hash_token(previous_token)))
    token = new_token()
    sess = UserSession(
        id=_hash_token(token),
        user_id=user.id,
        csrf_token=secrets.token_urlsafe(32),
        ip=ip,
        user_agent=(user_agent or "")[:255],
    )
    db.add(sess)
    db.commit()
    return token, sess


def load_session(db: Session, token: str | None) -> UserSession | None:
    """Devuelve la sesión válida o None. Borra sesiones expiradas o de usuarios inactivos."""
    if not token or len(token) > 128:
        return None
    sess = db.get(UserSession, _hash_token(token))
    if sess is None:
        return None
    settings = get_settings()
    now = utcnow()
    idle_expired = now - sess.last_seen_at > timedelta(minutes=settings.session_idle_minutes)
    abs_expired = now - sess.created_at > timedelta(hours=settings.session_absolute_hours)
    if idle_expired or abs_expired or not sess.user.is_active:
        db.delete(sess)
        db.commit()
        return None
    if now - sess.last_seen_at > _TOUCH_INTERVAL:
        sess.last_seen_at = now
        db.commit()
    return sess


def destroy_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(UserSession).where(UserSession.id == _hash_token(token)))
        db.commit()


def destroy_user_sessions(db: Session, user_id: int) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user_id))
    db.commit()


def purge_expired(db: Session) -> int:
    settings = get_settings()
    cutoff = utcnow() - timedelta(minutes=settings.session_idle_minutes)
    ids = db.scalars(select(UserSession.id).where(UserSession.last_seen_at < cutoff)).all()
    if ids:
        db.execute(delete(UserSession).where(UserSession.id.in_(ids)))
        db.commit()
    return len(ids)
