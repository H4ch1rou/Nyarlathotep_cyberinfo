from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from app.log import get_logger, setup_logging
from app.security.auth import AuthMiddleware
from app.security.csrf import csrf_protect
from app.security.deps import LoginRequired
from app.security.headers import SecurityHeadersMiddleware
from app.settings import BASE_DIR, get_settings
from app.web.routes import auth
from app.web.templating import render

log = get_logger("web")


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)

    app = FastAPI(
        title=settings.app_name,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(csrf_protect)],
    )
    # Orden: el último añadido se ejecuta primero. Las cabeceras envuelven todo.
    app.add_middleware(AuthMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)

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
    from app.web.routes import account, admin, articles, prefs

    app.include_router(articles.router)
    app.include_router(prefs.router)
    app.include_router(account.router)
    app.include_router(admin.router)


app = create_app()
