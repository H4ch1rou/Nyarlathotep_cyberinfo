"""Sección "Empresas vulneradas": víctimas de ransomware publicadas (fuente: ransomware.live)."""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import RansomwareVictim, User
from app.ransomware.countries import LATAM_CODES, flag
from app.ransomware.metrics import PERIODS, compute_metrics
from app.security.deps import optional_user
from app.settings import get_settings
from app.web.templating import render, templates

router = APIRouter()

ZONES = ("chile", "latam")
RANGES = ("today", "7d", "30d", "90d")
MAX_Q = 120
MAX_GROUPS_LISTED = 150


def _multi(params, key: str, allowed: set[str]) -> list[str]:
    out: list[str] = []
    for raw in params.getlist(key):
        for v in str(raw).split(","):
            v = v.strip()
            if v and v in allowed and v not in out:
                out.append(v)
    return out[:100]


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@dataclass
class VictimFilters:
    countries: list[str] = field(default_factory=list)
    zone: str = ""  # acceso rápido: chile | latam
    sectors: list[str] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    range: str = ""
    date_from: date | None = None
    date_to: date | None = None
    q: str = ""
    page: int = 1

    @classmethod
    def from_params(cls, params, countries: set[str], sectors: set[str], groups: set[str]):
        zone = params.get("zona", "")
        rng = params.get("range", "")
        try:
            page = max(1, min(int(params.get("page", 1)), 1000))
        except ValueError:
            page = 1
        return cls(
            countries=_multi(params, "pais", countries),
            zone=zone if zone in ZONES else "",
            sectors=_multi(params, "sector", sectors),
            groups=_multi(params, "grupo", groups),
            range=rng if rng in RANGES else "",
            date_from=_date(params.get("from")),
            date_to=_date(params.get("to")),
            q=(params.get("q") or "").strip()[:MAX_Q],
            page=page,
        )

    def query_string(self, **overrides) -> str:
        f = replace(self, **overrides) if overrides else self
        params: list[tuple[str, str]] = [("pais", c) for c in f.countries]
        if f.zone:
            params.append(("zona", f.zone))
        params += [("sector", s) for s in f.sectors]
        params += [("grupo", g) for g in f.groups]
        if f.range:
            params.append(("range", f.range))
        if f.date_from:
            params.append(("from", f.date_from.isoformat()))
        if f.date_to:
            params.append(("to", f.date_to.isoformat()))
        if f.q:
            params.append(("q", f.q))
        if f.page != 1:
            params.append(("page", str(f.page)))
        return urlencode(params)

    @property
    def active_count(self) -> int:
        return sum(
            [
                bool(self.countries or self.zone),
                bool(self.sectors),
                bool(self.groups),
                bool(self.range or self.date_from or self.date_to),
                bool(self.q),
            ]
        )


def build_victim_query(f: VictimFilters) -> Select:
    V = RansomwareVictim
    stmt = select(V)
    codes = set(f.countries)
    if f.zone == "chile":
        codes.add("CL")
    elif f.zone == "latam":
        codes.update(LATAM_CODES)
    if codes:
        stmt = stmt.where(V.country_code.in_(sorted(codes)))
    if f.sectors:
        stmt = stmt.where(V.sector.in_(f.sectors))
    if f.groups:
        stmt = stmt.where(V.group_name.in_(f.groups))
    tz = ZoneInfo(get_settings().display_timezone)
    now = datetime.now(tz)
    start = end = None
    if f.range == "today":
        start = datetime.combine(now.date(), time.min, tz)
    elif f.range in ("7d", "30d", "90d"):
        start = now - timedelta(days=int(f.range[:-1]))
    if f.date_from:
        start = datetime.combine(f.date_from, time.min, tz)
    if f.date_to:
        end = datetime.combine(f.date_to + timedelta(days=1), time.min, tz)
    if start:
        stmt = stmt.where(V.published_at >= start)
    if end:
        stmt = stmt.where(V.published_at < end)
    if f.q:
        like = "%" + f.q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(or_(V.name.ilike(like, escape="\\"), V.domain.ilike(like, escape="\\")))
    return stmt.order_by(V.published_at.desc(), V.id.desc())


def _facets(db: Session):
    V = RansomwareVictim
    countries = db.execute(
        select(V.country_code, V.country_name, func.count())
        .where(V.country_code.is_not(None))
        .group_by(V.country_code, V.country_name)
        .order_by(func.count().desc())
    ).all()
    sectors = db.execute(
        select(V.sector, func.count())
        .where(V.sector.is_not(None))
        .group_by(V.sector)
        .order_by(V.sector)
    ).all()
    groups = db.execute(
        select(V.group_name, func.count())
        .group_by(V.group_name)
        .order_by(func.count().desc(), V.group_name)
        .limit(MAX_GROUPS_LISTED)
    ).all()
    return countries, sectors, groups


templates.env.filters["flag"] = flag


@router.get("/empresas-vulneradas")
def victims_page(
    request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)
):
    countries, sectors, groups = _facets(db)
    filters = VictimFilters.from_params(
        request.query_params,
        {c for c, _, _ in countries},
        {s for s, _ in sectors},
        set(db.scalars(select(RansomwareVictim.group_name).distinct())),
    )
    page_size = get_settings().page_size
    stmt = build_victim_query(filters)
    rows = db.scalars(stmt.offset((filters.page - 1) * page_size).limit(page_size + 1)).all()
    ctx = {
        "filters": filters,
        "victims": rows[:page_size],
        "has_more": len(rows) > page_size,
        "next_qs": filters.query_string(page=filters.page + 1),
        "countries": countries,
        "sectors": sectors,
        "groups": groups,
        "latam_codes": LATAM_CODES,
    }
    is_htmx = request.headers.get("hx-request") == "true"
    if is_htmx and filters.page > 1:
        return render(request, "ransomware/_items.html", ctx)
    ctx["total"] = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    if is_htmx and request.headers.get("hx-target") == "victim-results":
        response = render(request, "ransomware/_results.html", ctx)
        qs = filters.query_string()
        response.headers["HX-Push-Url"] = (
            f"/empresas-vulneradas?{qs}" if qs else "/empresas-vulneradas"
        )
        return response
    return render(request, "ransomware/index.html", ctx)


@router.get("/empresas-vulneradas/metricas")
def victims_metrics(
    request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)
):
    zone = request.query_params.get("zona", "")
    period = request.query_params.get("periodo", "12m")
    metrics = compute_metrics(db, zone, period)
    ctx = {"m": metrics, "periods": PERIODS}
    if (
        request.headers.get("hx-request") == "true"
        and request.headers.get("hx-target") == "metrics"
    ):
        response = render(request, "ransomware/_metrics.html", ctx)
        params = {
            k: v
            for k, v in (("zona", metrics.zone), ("periodo", metrics.period))
            if v and v != "12m"
        }
        qs = urlencode(params)
        response.headers["HX-Push-Url"] = "/empresas-vulneradas/metricas" + (f"?{qs}" if qs else "")
        return response
    return render(request, "ransomware/metrics.html", ctx)
