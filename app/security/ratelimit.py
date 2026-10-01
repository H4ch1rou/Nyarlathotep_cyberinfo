"""Rate limiting del login con bloqueo temporal, persistido en BD (válido con varios workers)."""

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models import LoginAttempt, utcnow
from app.settings import get_settings

# La IP tolera más fallos que una cuenta (NAT compartido), pero también se bloquea.
IP_MULTIPLIER = 4


def _keys(email: str, ip: str | None) -> list[tuple[str, int]]:
    s = get_settings()
    keys = [(f"email:{email.strip().lower()}", s.login_max_attempts)]
    if ip:
        keys.append((f"ip:{ip}", s.login_max_attempts * IP_MULTIPLIER))
    return keys


def locked_until(db: Session, email: str, ip: str | None) -> datetime | None:
    now = utcnow()
    latest = None
    for key, _limit in _keys(email, ip):
        row = db.get(LoginAttempt, key)
        if row and row.locked_until and row.locked_until > now:
            latest = max(latest or row.locked_until, row.locked_until)
    return latest


def register_failure(db: Session, email: str, ip: str | None) -> None:
    s = get_settings()
    now = utcnow()
    window = timedelta(minutes=s.login_window_minutes)
    for key, limit in _keys(email, ip):
        row = db.get(LoginAttempt, key)
        if row is None:
            row = LoginAttempt(key=key, failures=0, first_failure_at=now)
            db.add(row)
        elif now - row.first_failure_at > window and not (
            row.locked_until and row.locked_until > now
        ):
            row.failures = 0
            row.first_failure_at = now
            row.locked_until = None
        row.failures += 1
        if row.failures >= limit:
            row.locked_until = now + timedelta(minutes=s.login_lockout_minutes)
    db.commit()


def reset(db: Session, email: str) -> None:
    row = db.get(LoginAttempt, f"email:{email.strip().lower()}")
    if row:
        db.delete(row)
        db.commit()
