"""Panel de administración: estado de fuentes, ingesta manual y usuarios. Solo rol admin
(validado en el servidor con require_admin en todas las rutas)."""

import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.ingest.pipeline import next_fetch_at, refresh_interval
from app.log import get_logger
from app.models import ROLES, FetchLog, IngestRequest, RansomwareVictim, Source, User, utcnow
from app.security.deps import require_admin
from app.security.passwords import hash_password, validate_password_strength
from app.security.sessions import destroy_user_sessions
from app.settings import get_settings
from app.web.templating import render

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
log = get_logger("admin")

RED_FAILURES = 3
STALE_AFTER = timedelta(hours=24)


def source_health(source: Source) -> str:
    """green | yellow | red | gray (deshabilitada) | none (sin corridas)."""
    if not source.enabled:
        return "gray"
    if source.last_fetch_at is None:
        return "none"
    stale = source.last_success_at is None or utcnow() - source.last_success_at > STALE_AFTER
    if source.consecutive_failures >= RED_FAILURES or stale:
        return "red"
    if source.consecutive_failures > 0:
        return "yellow"
    return "green"


def _ransomware_status(db: Session) -> dict:
    from app.ransomware.client import backoff_until
    from app.ransomware.ingest import load_status

    s = get_settings()
    status = load_status(db) or {}
    return {
        "enabled": s.ransomware_live_enabled,
        "mode": "PRO (API key)" if s.ransomware_live_api_key.get_secret_value() else "v2 pública",
        "every": s.ransomware_live_refresh_minutes,
        "status": status,
        "backoff_until": backoff_until(db),
        "total": db.scalar(select(func.count()).select_from(RansomwareVictim)),
    }


def _latest_request(db: Session) -> IngestRequest | None:
    return db.scalars(select(IngestRequest).order_by(IngestRequest.id.desc()).limit(1)).first()


# --- Fuentes ---------------------------------------------------------------------------------
@router.get("/sources")
def sources_panel(request: Request, db: Session = Depends(get_db)):
    sources = db.scalars(select(Source).order_by(Source.enabled.desc(), Source.name)).all()
    rows = [
        {
            "source": s,
            "health": source_health(s),
            "every": int(refresh_interval(s).total_seconds() // 60),
            "next_at": next_fetch_at(s) if s.enabled else None,
        }
        for s in sources
    ]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["health"]] = counts.get(r["health"], 0) + 1
    return render(
        request,
        "admin/sources.html",
        {
            "rows": rows,
            "counts": counts,
            "ingest": _latest_request(db),
            "ransomware": _ransomware_status(db),
            "tick": get_settings().ingest_tick_minutes,
            "default_every": get_settings().ingest_interval_minutes,
        },
    )


@router.get("/sources/{source_id}/logs")
def source_logs(request: Request, source_id: str, db: Session = Depends(get_db)):
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Fuente no encontrada")
    logs = db.scalars(
        select(FetchLog)
        .where(FetchLog.source_id == source_id)
        .order_by(FetchLog.started_at.desc())
        .limit(20)
    ).all()
    return render(request, "admin/_source_logs.html", {"source": source, "logs": logs})


@router.post("/ingest")
def ingest_now(request: Request, db: Session = Depends(get_db)):
    """Encola una ingesta para el worker. No bloquea: responde de inmediato."""
    user = request.state.user
    active = db.scalar(
        select(func.count())
        .select_from(IngestRequest)
        .where(IngestRequest.status.in_(("pending", "running")))
    )
    if not active:
        db.add(IngestRequest(requested_by=user.id))
        db.commit()
        log.info("ingest_requested", user_id=user.id)
    return render(request, "admin/_ingest_status.html", {"ingest": _latest_request(db)})


@router.get("/ingest/status")
def ingest_status(request: Request, db: Session = Depends(get_db)):
    return render(request, "admin/_ingest_status.html", {"ingest": _latest_request(db)})


# --- Usuarios --------------------------------------------------------------------------------
def _users_page(request: Request, db: Session, *, status_code: int = 200, **ctx):
    users = db.scalars(select(User).order_by(User.created_at)).all()
    return render(
        request,
        "admin/users.html",
        {"users": users, "roles": ROLES, **ctx},
        status_code=status_code,
    )


def _active_admins(db: Session) -> int:
    return db.scalar(
        select(func.count()).select_from(User).where(User.role == "admin", User.is_active)
    )


def _target(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    return user


@router.get("/users")
def users_panel(request: Request, db: Session = Depends(get_db)):
    return _users_page(request, db)


@router.post("/users")
def create_user(
    request: Request,
    email: str = Form(..., max_length=255),
    name: str = Form(..., max_length=120),
    role: str = Form("user"),
    password: str = Form(..., max_length=1024),
    db: Session = Depends(get_db),
):
    email = email.strip().lower()
    name = name.strip()
    form = {"email": email, "name": name, "role": role}
    error = None
    if "@" not in email or len(email) < 3:
        error = "Email inválido."
    elif not name:
        error = "El nombre es obligatorio."
    elif role not in ROLES:
        error = "Rol inválido."
    elif db.scalar(select(User).where(User.email == email)):
        error = "Ya existe un usuario con ese email."
    else:
        error = validate_password_strength(password)
    if error:
        return _users_page(request, db, status_code=400, error=error, form=form)
    db.add(User(email=email, name=name, role=role, password_hash=hash_password(password)))
    db.commit()
    log.info("user_created", by=request.state.user.id, email=email, role=role)
    return _users_page(request, db, message=f"Usuario {email} creado.")


@router.post("/users/{user_id}/active")
def toggle_active(request: Request, user_id: int, db: Session = Depends(get_db)):
    me = request.state.user
    user = _target(db, user_id)
    if user.id == me.id:
        return _users_page(request, db, status_code=400, error="No puedes desactivarte a ti mismo.")
    if user.is_active and user.role == "admin" and _active_admins(db) <= 1:
        return _users_page(request, db, status_code=400, error="Debe quedar al menos un admin.")
    user.is_active = not user.is_active
    db.commit()
    if not user.is_active:
        destroy_user_sessions(db, user.id)
    log.info("user_active_changed", by=me.id, user_id=user.id, active=user.is_active)
    state = "activado" if user.is_active else "desactivado"
    return _users_page(request, db, message=f"Usuario {user.email} {state}.")


@router.post("/users/{user_id}/role")
def change_role(
    request: Request, user_id: int, role: str = Form(...), db: Session = Depends(get_db)
):
    me = request.state.user
    user = _target(db, user_id)
    if role not in ROLES:
        return _users_page(request, db, status_code=400, error="Rol inválido.")
    if user.id == me.id and role != "admin":
        return _users_page(
            request, db, status_code=400, error="No puedes quitarte el rol de admin a ti mismo."
        )
    if user.role == "admin" and role != "admin" and _active_admins(db) <= 1:
        return _users_page(request, db, status_code=400, error="Debe quedar al menos un admin.")
    user.role = role
    db.commit()
    # Cambio de privilegios: forzar nuevo login.
    if user.id != me.id:
        destroy_user_sessions(db, user.id)
    log.info("user_role_changed", by=me.id, user_id=user.id, role=role)
    return _users_page(request, db, message=f"Rol de {user.email}: {role}.")


@router.post("/users/{user_id}/reset-password")
def reset_password(request: Request, user_id: int, db: Session = Depends(get_db)):
    """Genera una contraseña temporal aleatoria (se muestra una sola vez) y cierra sesiones."""
    me = request.state.user
    user = _target(db, user_id)
    temp = secrets.token_urlsafe(12) + "-Aa1"
    user.password_hash = hash_password(temp)
    db.commit()
    destroy_user_sessions(db, user.id)
    log.info("user_password_reset", by=me.id, user_id=user.id)
    return _users_page(request, db, reset_for=user.email, temp_password=temp)
