"""Middleware que resuelve la sesión del request y expone user/csrf en request.state."""

import secrets

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.db import SessionLocal
from app.security.sessions import load_session
from app.settings import get_settings

ANON_CSRF_COOKIE = "cyberinfo_csrf"


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        settings = get_settings()
        request.state.user = None
        request.state.session_token = None
        new_anon_token = None

        if not request.url.path.startswith("/static/"):
            token = request.cookies.get(settings.session_cookie_name)
            if token:
                with SessionLocal() as db:
                    sess = load_session(db, token)
                    if sess is not None:
                        request.state.user = sess.user
                        request.state.session_token = token
                        request.state.csrf_token = sess.csrf_token
            if request.state.user is None:
                anon = request.cookies.get(ANON_CSRF_COOKIE)
                if not anon or len(anon) > 128:
                    anon = new_anon_token = secrets.token_urlsafe(32)
                request.state.csrf_token = anon

        response = await call_next(request)

        if new_anon_token:
            response.set_cookie(
                ANON_CSRF_COOKIE,
                new_anon_token,
                httponly=True,
                secure=settings.cookie_secure,
                samesite="lax",
                path="/",
            )
        return response
