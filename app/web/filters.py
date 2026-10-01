"""Filtros del listado: se leen de la query string (URL compartible) y se validan contra
listas blancas; los valores desconocidos se ignoran."""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models import (
    CRITICALITIES,
    REGIONS,
    SOURCE_TYPES,
    Article,
    Category,
    UserArticleState,
    article_category,
)
from app.search import text_condition
from app.settings import get_settings

STATES = ("unread", "favorites", "read", "dismissed", "all")
SORTS = ("date", "criticality", "read")
RANGES = ("today", "7d", "30d")
LANGUAGES = ("en", "es")
MAX_QUERY_LEN = 200


def _multi(params, key: str, allowed: tuple[str, ...] | set[str] | None = None) -> list[str]:
    values = []
    for raw in params.getlist(key):
        for v in str(raw).split(","):
            v = v.strip()
            if v and (allowed is None or v in allowed) and v not in values:
                values.append(v)
    return values[:50]


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@dataclass
class ArticleFilters:
    sources: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    types: list[str] = field(default_factory=list)
    criticalities: list[str] = field(default_factory=list)
    regions: list[str] = field(default_factory=list)
    range: str = ""
    date_from: date | None = None
    date_to: date | None = None
    # Fecha de lectura: solo se aplica en la vista "Leídas".
    read_range: str = ""
    read_from: date | None = None
    read_to: date | None = None
    q: str = ""
    kev: bool = False
    state: str = "unread"
    sort: str = "date"
    page: int = 1

    @classmethod
    def from_params(
        cls, params, known_sources: set[str], known_categories: set[str]
    ) -> "ArticleFilters":
        state = params.get("state", "unread")
        sort = params.get("sort", "date")
        rng = params.get("range", "")
        read_rng = params.get("read_range", "")
        try:
            page = max(1, min(int(params.get("page", 1)), 1000))
        except ValueError:
            page = 1
        return cls(
            sources=_multi(params, "source", known_sources),
            languages=_multi(params, "lang", LANGUAGES),
            categories=_multi(params, "category", known_categories),
            types=_multi(params, "type", SOURCE_TYPES),
            criticalities=_multi(params, "crit", CRITICALITIES),
            regions=_multi(params, "region", REGIONS),
            range=rng if rng in RANGES else "",
            date_from=_date(params.get("from")),
            date_to=_date(params.get("to")),
            read_range=read_rng if read_rng in RANGES else "",
            read_from=_date(params.get("read_from")),
            read_to=_date(params.get("read_to")),
            q=(params.get("q") or "").strip()[:MAX_QUERY_LEN],
            kev=params.get("kev") in ("1", "true", "on"),
            state=state if state in STATES else "unread",
            sort=sort if sort in SORTS else "date",
            page=page,
        )

    # --- Serialización a query string -----------------------------------------------------
    def to_params(self, **overrides) -> list[tuple[str, str]]:
        f = replace(self, **overrides) if overrides else self
        params: list[tuple[str, str]] = []
        params += [("source", v) for v in f.sources]
        params += [("lang", v) for v in f.languages]
        params += [("category", v) for v in f.categories]
        params += [("type", v) for v in f.types]
        params += [("crit", v) for v in f.criticalities]
        params += [("region", v) for v in f.regions]
        if f.range:
            params.append(("range", f.range))
        if f.date_from:
            params.append(("from", f.date_from.isoformat()))
        if f.date_to:
            params.append(("to", f.date_to.isoformat()))
        if f.read_range:
            params.append(("read_range", f.read_range))
        if f.read_from:
            params.append(("read_from", f.read_from.isoformat()))
        if f.read_to:
            params.append(("read_to", f.read_to.isoformat()))
        if f.q:
            params.append(("q", f.q))
        if f.kev:
            params.append(("kev", "1"))
        if f.state != "unread":
            params.append(("state", f.state))
        if f.sort != "date":
            params.append(("sort", f.sort))
        if f.page != 1:
            params.append(("page", str(f.page)))
        return params

    def query_string(self, **overrides) -> str:
        return urlencode(self.to_params(**overrides))

    @property
    def active_count(self) -> int:
        return sum(
            [
                bool(self.sources),
                bool(self.languages),
                bool(self.categories),
                bool(self.types),
                bool(self.criticalities),
                bool(self.regions),
                bool(self.range or self.date_from or self.date_to),
                self.state == "read" and bool(self.read_range or self.read_from or self.read_to),
                bool(self.q),
                self.kev,
            ]
        )


def _date_bounds(
    rng: str, date_from: date | None, date_to: date | None
) -> tuple[datetime | None, datetime | None]:
    tz = ZoneInfo(get_settings().display_timezone)
    now = datetime.now(tz)
    start = end = None
    if rng == "today":
        start = datetime.combine(now.date(), time.min, tz)
    elif rng == "7d":
        start = now - timedelta(days=7)
    elif rng == "30d":
        start = now - timedelta(days=30)
    if date_from:
        start = datetime.combine(date_from, time.min, tz)
    if date_to:
        end = datetime.combine(date_to + timedelta(days=1), time.min, tz)
    return start, end


def build_query(db: Session, f: ArticleFilters, user_id: int) -> Select:
    state = aliased(UserArticleState)
    stmt = select(Article).outerjoin(
        state, and_(state.article_id == Article.id, state.user_id == user_id)
    )
    conds = []

    # Una fila por historia (artículo principal del cluster), salvo que se filtre por fuente:
    # en ese caso se muestran los artículos de esa fuente aunque no sean los principales.
    if not f.sources:
        conds.append(or_(Article.cluster_id.is_(None), Article.is_cluster_primary.is_(True)))
    else:
        conds.append(Article.source_id.in_(f.sources))
    if f.languages:
        conds.append(Article.language.in_(f.languages))
    if f.types:
        conds.append(Article.type.in_(f.types))
    if f.criticalities:
        conds.append(Article.criticality.in_(f.criticalities))
    if f.regions:
        conds.append(Article.region.in_(f.regions))
    if f.kev:
        conds.append(Article.in_kev.is_(True))
    if f.categories:
        conds.append(
            Article.id.in_(
                select(article_category.c.article_id)
                .join(Category, Category.id == article_category.c.category_id)
                .where(Category.slug.in_(f.categories))
            )
        )
    start, end = _date_bounds(f.range, f.date_from, f.date_to)
    if start:
        conds.append(Article.published_at >= start)
    if end:
        conds.append(Article.published_at < end)
    if f.q:
        cond = text_condition(db, f.q)
        if cond is not None:
            conds.append(cond)

    is_read = func.coalesce(state.is_read, False)
    is_dismissed = func.coalesce(state.is_dismissed, False)
    is_favorite = func.coalesce(state.is_favorite, False)
    if f.state == "unread":
        conds += [is_read.is_(False), is_dismissed.is_(False)]
    elif f.state == "favorites":
        conds += [is_favorite.is_(True), is_dismissed.is_(False)]
    elif f.state == "read":
        conds += [is_read.is_(True), is_dismissed.is_(False)]
        read_start, read_end = _date_bounds(f.read_range, f.read_from, f.read_to)
        if read_start:
            conds.append(state.read_at >= read_start)
        if read_end:
            conds.append(state.read_at < read_end)
    elif f.state == "dismissed":
        conds.append(is_dismissed.is_(True))
    else:  # all: todo menos las descartadas
        conds.append(is_dismissed.is_(False))

    stmt = stmt.where(*conds)
    if f.sort == "read":
        # Leídas más recientemente primero; las no leídas al final.
        stmt = stmt.order_by(
            state.read_at.is_(None), state.read_at.desc(), Article.published_at.desc()
        )
    elif f.sort == "criticality":
        stmt = stmt.order_by(
            Article.criticality_rank.desc(), Article.published_at.desc(), Article.id.desc()
        )
    else:
        stmt = stmt.order_by(Article.published_at.desc(), Article.id.desc())
    return stmt
