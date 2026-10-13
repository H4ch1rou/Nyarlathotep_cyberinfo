"""Listado de noticias con filtros y acciones por usuario (HTMX)."""

from dataclasses import dataclass, field

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Article, Category, Source, User, UserArticleState, utcnow
from app.security.deps import current_user, optional_user
from app.settings import get_settings
from app.web.filters import ArticleFilters, build_query
from app.web.templating import render

router = APIRouter()

# La lectura se registra al abrir el link (POST /articles/{id}/read); la única acción manual
# es favorita.
ACTIONS = {"favorite": "is_favorite"}


@dataclass
class ArticleView:
    article: Article
    state: UserArticleState | None
    also_in: list[Article] = field(default_factory=list)

    @property
    def is_favorite(self) -> bool:
        return bool(self.state and self.state.is_favorite)

    @property
    def is_read(self) -> bool:
        return bool(self.state and self.state.is_read)

    @property
    def read_at(self):
        return self.state.read_at if self.state and self.state.is_read else None


def _lookups(db: Session) -> tuple[list[Source], list[Category]]:
    sources = db.scalars(select(Source).order_by(Source.name)).all()
    categories = db.scalars(select(Category).order_by(Category.name)).all()
    return sources, categories


def _views(db: Session, articles: list[Article], user_id: int | None) -> list[ArticleView]:
    ids = [a.id for a in articles]
    states = (
        {
            s.article_id: s
            for s in db.scalars(
                select(UserArticleState).where(
                    UserArticleState.user_id == user_id, UserArticleState.article_id.in_(ids)
                )
            )
        }
        if user_id
        else {}
    )
    cluster_ids = {a.cluster_id for a in articles if a.cluster_id}
    members: dict[int, list[Article]] = {}
    if cluster_ids:
        for m in db.scalars(
            select(Article)
            .where(Article.cluster_id.in_(cluster_ids))
            .order_by(Article.published_at)
        ):
            members.setdefault(m.cluster_id, []).append(m)
    return [
        ArticleView(
            article=a,
            state=states.get(a.id),
            also_in=[m for m in members.get(a.cluster_id, []) if m.id != a.id],
        )
        for a in articles
    ]


@router.get("/")
def index(
    request: Request,
    user: User | None = Depends(optional_user),
    db: Session = Depends(get_db),
):
    """Lectura pública. Con sesión se aplican favoritas/lecturas del usuario."""
    sources, categories = _lookups(db)
    filters = ArticleFilters.from_params(
        request.query_params, {s.id for s in sources}, {c.slug for c in categories}
    )
    if user is None:
        # Sin cuenta no hay favoritas ni lecturas: se muestran todas las noticias.
        filters.state = "unread"
        filters.read_range, filters.read_from, filters.read_to = "", None, None
        if filters.sort == "read":
            filters.sort = "date"
    user_id = user.id if user else 0
    page_size = get_settings().page_size
    stmt = build_query(db, filters, user_id)
    rows = db.scalars(stmt.offset((filters.page - 1) * page_size).limit(page_size + 1)).all()
    has_more = len(rows) > page_size
    items = _views(db, list(rows[:page_size]), user_id)
    ctx = {
        "filters": filters,
        "items": items,
        "has_more": has_more,
        "next_qs": filters.query_string(page=filters.page + 1),
        "sources": sources,
        "categories": categories,
    }
    is_htmx = request.headers.get("hx-request") == "true"
    if is_htmx and filters.page > 1:
        return render(request, "partials/_items.html", ctx)
    ctx["total"] = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    if is_htmx and request.headers.get("hx-target") == "results":
        response = render(request, "partials/_results.html", ctx)
        # URL limpia y compartible (sin campos vacíos del formulario).
        qs = filters.query_string()
        response.headers["HX-Push-Url"] = f"/?{qs}" if qs else "/"
        return response
    return render(request, "articles.html", ctx)


@router.post("/articles/{article_id}/state")
def set_state(
    request: Request,
    article_id: int,
    action: str = Form(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Alterna favorita. El usuario sale SIEMPRE de la sesión: no hay forma
    de indicar otro user_id (sin IDOR)."""
    column = ACTIONS.get(action)
    if column is None:
        raise HTTPException(status_code=400, detail="Acción inválida")
    article, state = _article_and_state(db, article_id, user.id)
    value = not bool(getattr(state, column))
    setattr(state, column, value)
    state.updated_at = utcnow()
    db.commit()
    view = _views(db, [article], user.id)[0]
    return render(request, "partials/_item.html", {"item": view})


@router.post("/articles/{article_id}/read")
def mark_read(
    request: Request,
    article_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Se invoca al abrir el link original. Idempotente: marca como leída y guarda la fecha
    de la primera lectura (abrirla de nuevo no la cambia)."""
    article, state = _article_and_state(db, article_id, user.id)
    if not state.is_read or state.read_at is None:
        state.is_read = True
        state.read_at = state.read_at or utcnow()
        state.updated_at = utcnow()
        db.commit()
    view = _views(db, [article], user.id)[0]
    return render(request, "partials/_item.html", {"item": view})


def _article_and_state(
    db: Session, article_id: int, user_id: int
) -> tuple[Article, UserArticleState]:
    """El user_id sale SIEMPRE de la sesión (sin IDOR)."""
    article = db.get(Article, article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="Artículo no encontrado")
    state = db.get(UserArticleState, (user_id, article_id))
    if state is None:
        state = UserArticleState(
            user_id=user_id,
            article_id=article_id,
            is_favorite=False,
            is_read=False,
            is_dismissed=False,
        )
        db.add(state)
    return article, state
