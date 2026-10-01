"""Cabeceras de seguridad (CSP estricta compatible con HTMX vendorizado y CSS compilado)."""

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.settings import get_settings


def build_csp(dev_tailwind_cdn: bool = False) -> str:
    script_src = "'self'"
    style_src = "'self'"
    if dev_tailwind_cdn:
        # Solo desarrollo: el CDN "play" de Tailwind inyecta <style> en tiempo de ejecución.
        script_src += " https://cdn.tailwindcss.com"
        style_src += " 'unsafe-inline'"
    return "; ".join(
        [
            "default-src 'self'",
            f"script-src {script_src}",
            f"style-src {style_src}",
            "img-src 'self' data:",
            "font-src 'self'",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app):
        super().__init__(app)
        settings = get_settings()
        self.csp = build_csp(settings.dev_tailwind_cdn)
        self.hsts = settings.cookie_secure

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("Content-Security-Policy", self.csp)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if self.hsts:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if "text/html" in h.get("content-type", ""):
            h.setdefault("Cache-Control", "no-store")
        return response
