"""Server-Sent Events: GET /stream/noticias.

Protocolo:
- `retry: 5000` y un evento `sync` con el id base, para que el navegador tenga un Last-Event-ID
  aunque no lleguen noticias antes de una caída.
- Cada noticia nueva que cumple los filtros del usuario es un evento `noticia` con
  `id: <id del artículo>` y como datos el HTML de la tarjeta ya renderizado (Jinja2).
- Un comentario `: ping` cada SSE_HEARTBEAT_SECONDS mantiene viva la conexión en proxies.
- Reconexión: Last-Event-ID (cabecera, la envía el navegador) o `last_event_id` (query, la
  usa el frontend cuando htmx recrea el EventSource) → se reenvía lo que se perdió.
"""

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.db import SessionLocal
from app.log import get_logger
from app.models import Article, Category, Source, User
from app.realtime.hub import current_max_article_id, get_hub
from app.security.deps import optional_user
from app.settings import get_settings
from app.web.filters import ArticleFilters, build_query
from app.web.routes.articles import _views
from app.web.templating import templates

router = APIRouter()
log = get_logger("realtime.stream")

MAX_ID_LEN = 18


def _parse_event_id(value: str | None) -> int | None:
    if value and value.isdigit() and len(value) <= MAX_ID_LEN:
        return int(value)
    return None


def format_event(event: str, data: str, event_id: int | None = None) -> str:
    lines = [f"event: {event}"]
    if event_id is not None:
        lines.append(f"id: {event_id}")
    # Una línea "data:" por línea del HTML (el cliente las une con \n).
    lines += [f"data: {line}" for line in data.replace("\r", "").split("\n")]
    return "\n".join(lines) + "\n\n"


def _load_filters(params) -> ArticleFilters:
    with SessionLocal() as db:
        sources = set(db.scalars(select(Source.id)))
        categories = set(db.scalars(select(Category.slug)))
    return ArticleFilters.from_params(params, sources, categories)


def fetch_cards(filters: ArticleFilters, user: User | None, after_id: int) -> list[tuple[int, str]]:
    """Tarjetas renderizadas de los artículos con id > after_id que cumplen los filtros,
    en orden ascendente (las más nuevas al final, para insertarlas con afterbegin)."""
    limit = get_settings().sse_replay_limit
    user_id = user.id if user else 0
    with SessionLocal() as db:
        stmt = (
            build_query(db, filters, user_id)
            .where(Article.id > after_id)
            .order_by(None)
            .order_by(Article.id.desc())
            .limit(limit)
        )
        articles = list(reversed(db.scalars(stmt).unique().all()))
        if not articles:
            return []
        template = templates.get_template("partials/_item.html")
        return [
            (v.article.id, template.render(item=v, user=user))
            for v in _views(db, articles, user_id)
        ]


async def event_stream(
    request: Request,
    filters: ArticleFilters,
    user: User | None,
    limiter_key: str,
    last_id: int | None,
) -> AsyncIterator[str]:
    hub = get_hub()
    settings = get_settings()
    sub = hub.subscribe()  # antes de fijar la base: no se pierde nada entre medio
    try:
        baseline = await run_in_threadpool(current_max_article_id)
        cursor = baseline if last_id is None else min(last_id, baseline)
        yield "retry: 5000\n\n"
        yield format_event("sync", "sync", event_id=cursor)
        log.info("sse_open", client=limiter_key, resume_from=last_id)

        pending = last_id is not None and last_id < baseline  # hay que reenviar lo perdido
        while True:
            if pending or sub.lagged:
                sub.lagged = False
                pending = False
                cards = await run_in_threadpool(fetch_cards, filters, user, cursor)
                for article_id, html in cards:
                    yield format_event("noticia", html, event_id=article_id)
                    cursor = max(cursor, article_id)
            try:
                event = await sub.get(timeout=settings.sse_heartbeat_seconds)
            except TimeoutError:
                if await request.is_disconnected():
                    break
                yield ": ping\n\n"
                continue
            if await request.is_disconnected():
                break
            if event.max_id > cursor:
                pending = True
    finally:
        # También se ejecuta cuando se cancela la tarea porque el cliente cerró la conexión.
        hub.unsubscribe(sub)
        hub.limiter.release(limiter_key)
        log.info("sse_close", client=limiter_key)


@router.get("/stream/noticias")
async def stream_noticias(request: Request, user: User | None = Depends(optional_user)):
    """Público. El límite de conexiones se cuenta por usuario o, si es anónimo, por IP."""
    hub = get_hub()
    client_ip = request.client.host if request.client else "unknown"
    limiter_key = f"user:{user.id}" if user else f"ip:{client_ip}"
    if not hub.limiter.acquire(limiter_key):
        log.warning("sse_limit_reached", client=limiter_key)
        return PlainTextResponse("Demasiadas conexiones en tiempo real abiertas", status_code=429)
    try:
        filters = await run_in_threadpool(_load_filters, request.query_params)
    except Exception:
        hub.limiter.release(limiter_key)
        raise
    if user is None:
        filters.state = "unread"  # sin cuenta no hay estado: todas las noticias
    last_id = _parse_event_id(request.headers.get("last-event-id"))
    from_query = _parse_event_id(request.query_params.get("last_event_id"))
    if from_query is not None:
        last_id = max(last_id or 0, from_query)
    return StreamingResponse(
        event_stream(request, filters, user, limiter_key, last_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",  # nginx: no bufferizar el stream
            "Connection": "keep-alive",
        },
    )
