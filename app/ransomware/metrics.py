"""Métricas de "Empresas vulneradas": KPIs, casos por mes, países por año y sectores.

La agregación se hace en Python sobre las filas del periodo (portable SQLite/PostgreSQL y con
meses calculados en DISPLAY_TIMEZONE, no en UTC).
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import RansomwareVictim, utcnow
from app.ransomware.countries import LATAM_CODES, flag
from app.settings import get_settings

PERIODS = {"12m": 12, "24m": 24, "all": None}
ZONES = ("chile", "latam")
MAX_MONTHS_ALL = 36
TOP_COUNTRIES = 10
TOP_SECTORS = 8
TOP_GROUPS = 8
TOP_LATAM = 8
HEAT_BINS = 7
MONTHS_ES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


@dataclass
class MonthBar:
    year: int
    month: int
    count: int
    pct: float = 0.0  # altura relativa al máximo (0-100)
    labeled: bool = False  # etiqueta directa (máximo y último mes)
    x_pct: float = 0.0  # centro de la columna (0-100), para marcadores en HTML

    @property
    def label(self) -> str:
        return f"{MONTHS_ES[self.month - 1]} {self.year}"

    @property
    def short(self) -> str:
        return MONTHS_ES[self.month - 1]

    @property
    def first_day(self) -> date:
        return date(self.year, self.month, 1)

    @property
    def last_day(self) -> date:
        nxt = date(self.year + (self.month == 12), self.month % 12 + 1, 1)
        return nxt - timedelta(days=1)


@dataclass
class HeatCell:
    year: int
    count: int
    bin: int  # 0 = sin casos; 1..HEAT_BINS de menor a mayor


@dataclass
class CountryRow:
    code: str | None
    name: str
    flag: str
    total: int
    cells: list[HeatCell]
    is_other: bool = False


@dataclass
class SectorBar:
    name: str
    count: int
    pct: float
    share: float  # % del total del periodo
    muted: bool = False  # "Otros" / "Sin clasificar"
    filter_value: str | None = None


@dataclass
class Kpis:
    total: int = 0
    last30: int = 0
    prev30: int = 0
    countries: int = 0
    groups: int = 0
    top_sector: str | None = None

    @property
    def delta(self) -> int:
        return self.last30 - self.prev30

    @property
    def delta_pct(self) -> float | None:
        return None if self.prev30 == 0 else self.delta * 100 / self.prev30


@dataclass
class RankBar:
    """Barra de un ranking (grupos, países de Latinoamérica)."""

    name: str
    count: int
    pct: float
    share: float
    code: str | None = None
    flag: str = ""
    highlight: bool = False  # énfasis (p. ej. Chile en el ranking latinoamericano)


@dataclass
class Trend:
    """Línea de casos por mes. Coordenadas en un viewBox 0-1000 × 0-100 (y invertida)."""

    line: str  # puntos de los meses completos
    partial: str  # tramo hacia el mes en curso (punteado: datos incompletos)
    area: str
    average: float  # promedio de los meses completos
    last_complete: MonthBar | None
    previous: MonthBar | None

    @property
    def delta_pct(self) -> float | None:
        if not self.last_complete or not self.previous or not self.previous.count:
            return None
        return (self.last_complete.count - self.previous.count) * 100 / self.previous.count


@dataclass
class Metrics:
    zone: str
    period: str
    kpis: Kpis
    months: list[MonthBar]
    month_ticks: list[int]
    years: list[int]
    countries: list[CountryRow]
    unknown_country: int
    sectors: list[SectorBar]
    trend: Trend | None = None
    groups: list[RankBar] = field(default_factory=list)
    groups_total: int = 0
    latam: list[RankBar] = field(default_factory=list)
    since: date | None = None
    empty: bool = field(default=False)


def nice_ticks(max_value: int, count: int = 4) -> list[int]:
    """Ticks redondos (0, 25, 50…) que cubren `max_value`."""
    if max_value <= 0:
        return [0, 1]
    raw = max_value / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    step = max(1, int(step))
    top = step * math.ceil(max_value / step)
    return list(range(0, top + 1, step))


def _bin(count: int, max_count: int) -> int:
    """Tono 1..HEAT_BINS en escala de raíz cuadrada: la distribución tiene cola larga (un país
    suele concentrar la mayoría) y con escala lineal el resto quedaría en el mismo tono. El
    valor exacto va impreso en cada celda."""
    if count <= 0 or max_count <= 0:
        return 0
    return max(1, math.ceil(math.sqrt(count / max_count) * HEAT_BINS))


def _month_start(d: date, months_back: int) -> date:
    y, m = d.year, d.month - months_back
    while m <= 0:
        y, m = y - 1, m + 12
    return date(y, m, 1)


def _trend(months: list[MonthBar]) -> Trend | None:
    if not months:
        return None
    n = len(months)

    # Cada mes al centro de su columna: coincide con la zona de hover y la etiqueta del eje.
    def x(i: int) -> float:
        return (i + 0.5) * 1000 / n

    def point(i: int, b: MonthBar) -> str:
        return f"{x(i):.1f},{100 - b.pct:.1f}"

    points = [point(i, b) for i, b in enumerate(months)]
    complete = months[:-1]  # el último mes está en curso
    line = " ".join(points[:-1]) if n > 1 else points[0]
    partial = " ".join(points[-2:]) if n > 1 else ""
    area = f"M{x(0):.1f},100 L{' L'.join(points)} L{x(n - 1):.1f},100 Z"
    average = sum(b.count for b in complete) / len(complete) if complete else 0.0
    return Trend(
        line=line,
        partial=partial,
        area=area,
        average=average,
        last_complete=complete[-1] if complete else None,
        previous=complete[-2] if len(complete) > 1 else None,
    )


def compute_metrics(db: Session, zone: str = "", period: str = "12m") -> Metrics:
    zone = zone if zone in ZONES else ""
    period = period if period in PERIODS else "12m"
    tz = ZoneInfo(get_settings().display_timezone)
    now = utcnow()
    today = now.astimezone(tz).date()
    n_months = PERIODS[period]
    since = _month_start(today, n_months - 1) if n_months else None

    V = RansomwareVictim
    stmt = select(V.published_at, V.country_code, V.country_name, V.sector, V.group_name)
    if zone == "chile":
        stmt = stmt.where(V.country_code == "CL")
    elif zone == "latam":
        stmt = stmt.where(V.country_code.in_(LATAM_CODES))
    if since:
        stmt = stmt.where(V.published_at >= datetime.combine(since, datetime.min.time(), tz))
    rows = db.execute(stmt).all()

    local = [(r.published_at.astimezone(tz), r) for r in rows]
    kpis = Kpis(total=len(rows))
    kpis.last30 = sum(1 for _, r in local if r.published_at >= now - timedelta(days=30))
    kpis.prev30 = sum(
        1 for _, r in local if now - timedelta(days=60) <= r.published_at < now - timedelta(days=30)
    )
    kpis.countries = len({r.country_code for r in rows if r.country_code})
    kpis.groups = len({r.group_name for r in rows})

    # --- Casos por mes ----------------------------------------------------------------------
    by_month = Counter((d.year, d.month) for d, _ in local)
    if n_months is None:
        first = min(by_month) if by_month else (today.year, today.month)
        span = (today.year - first[0]) * 12 + today.month - first[1] + 1
        n_months_eff = max(1, min(span, MAX_MONTHS_ALL))
    else:
        n_months_eff = n_months
    months = []
    for back in range(n_months_eff - 1, -1, -1):
        start = _month_start(today, back)
        months.append(MonthBar(start.year, start.month, by_month.get((start.year, start.month), 0)))
    max_month = max((m.count for m in months), default=0)
    ticks = nice_ticks(max_month)
    for i, m in enumerate(months):
        m.pct = m.count * 100 / ticks[-1] if ticks[-1] else 0
        m.x_pct = (i + 0.5) * 100 / len(months)
    if months:
        months[-1].labeled = True
        peak = max(months, key=lambda m: m.count)
        if peak.count:
            peak.labeled = True

    # --- Países por año -----------------------------------------------------------------------
    years = sorted({d.year for d, _ in local}) or [today.year]
    per_country: dict[str, Counter] = defaultdict(Counter)
    names: dict[str, str] = {}
    unknown = 0
    for d, r in local:
        if not r.country_code:
            unknown += 1
            continue
        per_country[r.country_code][d.year] += 1
        names[r.country_code] = r.country_name or r.country_code
    ranked = sorted(per_country.items(), key=lambda kv: (-sum(kv[1].values()), names[kv[0]]))
    top, rest = ranked[:TOP_COUNTRIES], ranked[TOP_COUNTRIES:]
    other = Counter()
    for _, c in rest:
        other.update(c)
    # La fila "Otros" suma muchos países: queda fuera de la escala (se muestra en neutro) para
    # no aplastar los tonos de los países individuales.
    max_cell = max([v for _, c in top for v in c.values()] + [0])
    countries = [
        CountryRow(
            code=code,
            name=names[code],
            flag=flag(code),
            total=sum(c.values()),
            cells=[HeatCell(y, c.get(y, 0), _bin(c.get(y, 0), max_cell)) for y in years],
        )
        for code, c in top
    ]
    if rest:
        countries.append(
            CountryRow(
                code=None,
                name=f"Otros {len(rest)} países",
                flag="",
                total=sum(other.values()),
                cells=[HeatCell(y, other.get(y, 0), 0) for y in years],
                is_other=True,
            )
        )

    # --- Sectores -------------------------------------------------------------------------------
    sector_counts = Counter(r.sector for r in rows if r.sector)
    unclassified = sum(1 for r in rows if not r.sector)
    ranked_sectors = sector_counts.most_common()
    kpis.top_sector = ranked_sectors[0][0] if ranked_sectors else None
    shown = ranked_sectors[:TOP_SECTORS]
    rest_count = sum(c for _, c in ranked_sectors[TOP_SECTORS:])
    max_sector = max([c for _, c in shown] + [rest_count, unclassified, 0])
    total = len(rows) or 1
    sectors = [
        SectorBar(name, c, c * 100 / max_sector, c * 100 / total, filter_value=name)
        for name, c in shown
    ]
    if rest_count:
        n_rest = len(ranked_sectors) - TOP_SECTORS
        sectors.append(
            SectorBar(
                f"Otros {n_rest} sectores",
                rest_count,
                rest_count * 100 / max_sector,
                rest_count * 100 / total,
                muted=True,
            )
        )
    if unclassified:
        sectors.append(
            SectorBar(
                "Sin clasificar",
                unclassified,
                unclassified * 100 / max_sector,
                unclassified * 100 / total,
                muted=True,
            )
        )

    # --- Tendencia (línea) ------------------------------------------------------------------
    trend = _trend(months)

    # --- Grupos más activos -------------------------------------------------------------------
    group_counts = Counter(r.group_name for r in rows).most_common()
    top_groups = group_counts[:TOP_GROUPS]
    max_group = top_groups[0][1] if top_groups else 0
    groups = [RankBar(name, c, c * 100 / max_group, c * 100 / total) for name, c in top_groups]

    # --- Latinoamérica por país (Chile destacado) -----------------------------------------------
    latam_counts = Counter(r.country_code for r in rows if r.country_code in LATAM_CODES)
    top_latam = latam_counts.most_common(TOP_LATAM)
    max_latam = top_latam[0][1] if top_latam else 0
    latam_total = sum(latam_counts.values()) or 1  # % sobre la región, no sobre el mundo
    latam = [
        RankBar(
            names.get(code, code),
            c,
            c * 100 / max_latam,
            c * 100 / latam_total,
            code=code,
            flag=flag(code),
            highlight=code == "CL",
        )
        for code, c in top_latam
    ]

    return Metrics(
        trend=trend,
        groups=groups,
        groups_total=len(group_counts),
        latam=latam,
        zone=zone,
        period=period,
        kpis=kpis,
        months=months,
        month_ticks=ticks,
        years=years,
        countries=countries,
        unknown_country=unknown,
        sectors=sectors,
        since=since,
        empty=not rows,
    )
