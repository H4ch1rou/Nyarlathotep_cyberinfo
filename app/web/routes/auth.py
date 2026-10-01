from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.log import get_logger
from app.models import User, utcnow
from app.security import ratelimit
from app.security.passwords import hash_password, needs_rehash, verify_password
from app.security.sessions import create_session, destroy_session
from app.settings import get_settings
from app.web.templating import render

router = APIRouter()
log = get_logger("auth")

GENERIC_ERROR = "Credenciales inválidas."


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.get("/login")
def login_form(request: Request):
    if getattr(request.state, "user", None):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html")


@router.post("/login")
def login(
    request: Request,
    email: str = Form(..., max_length=255),
    password: str = Form(..., max_length=1024),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    email = email.strip().lower()
    ip = client_ip(request)

    locked = ratelimit.locked_until(db, email, ip)
    if locked:
        log.warning("login_locked", email=email, ip=ip)
        minutes = max(1, int((locked - utcnow()).total_seconds() // 60) + 1)
        return render(
            request,
            "login.html",
            {"error": f"Demasiados intentos. Intenta de nuevo en {minutes} min.", "email": email},
            status_code=429,
        )

    user = db.scalar(select(User).where(User.email == email))
    ok = verify_password(user.password_hash if user else None, password)
    if not ok or user is None or not user.is_active:
        ratelimit.register_failure(db, email, ip)
        log.warning("login_failed", email=email, ip=ip)
        return render(
            request, "login.html", {"error": GENERIC_ERROR, "email": email}, status_code=401
        )

    ratelimit.reset(db, email)
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = utcnow()
    db.commit()

    token, _ = create_session(
        db,
        user,
        previous_token=request.cookies.get(settings.session_cookie_name),
        ip=ip,
        user_agent=request.headers.get("user-agent"),
    )
    log.info("login_ok", user_id=user.id, ip=ip)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        settings.session_cookie_name,
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    destroy_session(db, request.cookies.get(settings.session_cookie_name))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(settings.session_cookie_name, path="/")
    return response
