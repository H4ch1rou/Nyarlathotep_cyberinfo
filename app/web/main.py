from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.log import get_logger, setup_logging
from app.realtime.hub import get_hub
from app.security.auth import AuthMiddleware
from app.security.csrf import csrf_protect
from app.security.deps import LoginRequired
from app.security.headers import SecurityHeadersMiddleware
from app.security.limits import BodySizeLimitMiddleware
from app.settings import BASE_DIR, Settings, get_settings
from app.web.routes import auth
from app.web.templating import render

log = get_logger("web")


def insecure_config_warnings(settings: Settings) -> list[str]:
    warnings = []
    if settings.environment == "production":
        if not settings.cookie_secure:
            warnings.append("COOKIE_SECURE=false en producción: la cookie de sesión viaja por HTTP")
        if settings.dev_tailwind_cdn:
            warnings.append("DEV_TAILWIND_CDN=true en producción: la CSP permite 'unsafe-inline'")
    return warnings


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await get_hub().shutdown()

    app = FastAPI(
        lifespan=lifespan,
        title=settings.app_name,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(csrf_protect)],
    )
    for warning in insecure_config_warnings(settings):
        log.warning("insecure_config", detail=warning)

    # Orden: el último añadido se ejecuta primero.
    app.add_middleware(AuthMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)
    # Con ALLOWED_HOSTS=["*"] (por defecto) se acepta cualquier Host; si se restringe, se
    # rechazan cabeceras Host no esperadas.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    app.mount(
        "/static", StaticFiles(directory=str(BASE_DIR / "app" / "web" / "static")), name="static"
    )

    app.include_router(auth.router)
    _register_feature_routers(app)

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, _exc: LoginRequired):
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        if request.headers.get("hx-request"):
            return HTMLResponse(str(exc.detail), status_code=exc.status_code)
        return render(
            request,
            "error.html",
            {"status": exc.status_code, "detail": exc.detail},
            status_code=exc.status_code,
        )

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return {"status": "ok"}

    return app


def _register_feature_routers(app: FastAPI) -> None:
    """Routers de funcionalidades; se importan aquí para mantener create_app legible."""
    from app.web.routes import account, admin, articles, prefs, ransomware, stream

    app.include_router(articles.router)
    app.include_router(prefs.router)
    app.include_router(account.router)
    app.include_router(admin.router)
    app.include_router(stream.router)
    app.include_router(ransomware.router)


app = create_app()
