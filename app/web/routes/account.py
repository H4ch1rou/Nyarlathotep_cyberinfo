"""Cuenta propia: cambio de contraseña (necesario tras un reseteo por el admin)."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security.deps import current_user
from app.security.passwords import hash_password, validate_password_strength, verify_password
from app.security.sessions import create_session, destroy_user_sessions
from app.settings import get_settings
from app.web.templating import render

router = APIRouter(prefix="/account")


@router.get("/password")
def password_form(request: Request, user: User = Depends(current_user)):
    return render(request, "account_password.html")


@router.post("/password")
def change_password(
    request: Request,
    current: str = Form(..., max_length=1024),
    new: str = Form(..., max_length=1024),
    confirm: str = Form(..., max_length=1024),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    db_user = db.get(User, user.id)
    error = None
    if not verify_password(db_user.password_hash, current):
        error = "La contraseña actual no es correcta."
    elif new != confirm:
        error = "Las contraseñas nuevas no coinciden."
    else:
        error = validate_password_strength(new)
    if error:
        return render(request, "account_password.html", {"error": error}, status_code=400)
    db_user.password_hash = hash_password(new)
    db.commit()
    # Cierra todas las sesiones (incluidas otras abiertas) y abre una nueva para este navegador.
    destroy_user_sessions(db, db_user.id)
    settings = get_settings()
    token, _ = create_session(
        db,
        db_user,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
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
