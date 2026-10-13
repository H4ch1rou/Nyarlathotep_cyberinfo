"""Dashboard de métricas de Empresas vulneradas: agregaciones y vista."""

import hashlib
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from app.models import RansomwareVictim, utcnow
from app.ransomware.metrics import TOP_COUNTRIES, TOP_SECTORS, compute_metrics, nice_ticks
from app.settings import get_settings
from tests.conftest import login, make_user

TZ = ZoneInfo(get_settings().display_timezone)


def add(db, *, days_ago, country="US", sector="Healthcare", group="akira", name=None):
    published = utcnow() - timedelta(days=days_ago)
    name = name or f"Victim {country} {sector} {days_ago} {group}"
    db.add(
        RansomwareVictim(
            dedup_key=hashlib.sha256(name.encode()).hexdigest(),
            name=name,
            country_code=country,
            country_name={"US": "Estados Unidos", "CL": "Chile", "BR": "Brasil"}.get(
                country, country
            ),
            sector=sector,
            group_name=group,
            published_at=published,
            description="",
            source_url="https://www.ransomware.live/id/x",
        )
    )


@pytest.fixture
def seeded(db):
    for d in (1, 2, 3, 10):
        add(db, days_ago=d, country="US", sector="Healthcare")
    add(db, days_ago=5, country="CL", sector="Government & Defense", group="lockbit5")
    add(db, days_ago=40, country="CL", sector="Healthcare", group="qilin")
    add(db, days_ago=45, country="BR", sector=None, group="qilin")
    add(db, days_ago=50, country=None, sector="Manufacturing", group="play")
    add(db, days_ago=500, country="US", sector="Manufacturing")  # fuera de 12 meses
    db.commit()


def test_nice_ticks():
    assert nice_ticks(0) == [0, 1]
    assert nice_ticks(7) == [0, 2, 4, 6, 8]
    assert nice_ticks(100) == [0, 25, 50, 75, 100]
    assert nice_ticks(1234)[-1] >= 1234


def test_kpis_and_period(db, seeded):
    m = compute_metrics(db, "", "12m")
    assert m.kpis.total == 8  # excluye la de hace 500 días
    assert m.kpis.last30 == 5 and m.kpis.prev30 == 3
    assert m.kpis.delta == 2 and round(m.kpis.delta_pct) == 67
    assert m.kpis.countries == 3 and m.kpis.groups == 4
    assert m.kpis.top_sector == "Healthcare"
    assert compute_metrics(db, "", "all").kpis.total == 9


def test_months_series_is_continuous(db, seeded):
    m = compute_metrics(db, "", "12m")
    assert len(m.months) == 12
    now_local = utcnow().astimezone(TZ)
    assert (m.months[-1].year, m.months[-1].month) == (now_local.year, now_local.month)
    assert sum(b.count for b in m.months) == 8
    assert any(b.count == 0 for b in m.months)  # meses sin casos también aparecen
    assert m.months[-1].labeled  # último mes etiquetado
    assert sum(b.labeled for b in m.months) <= 2  # etiquetado selectivo
    assert all(0 <= b.pct <= 100 for b in m.months)
    assert m.month_ticks[-1] >= max(b.count for b in m.months)
    assert len(compute_metrics(db, "", "24m").months) == 24


def test_countries_by_year_heatmap(db, seeded):
    m = compute_metrics(db, "", "all")
    assert m.years == sorted(m.years) and len(m.years) >= 1
    us = next(r for r in m.countries if r.code == "US")
    assert us.total == 5 and us.flag == "🇺🇸"
    assert sum(c.count for c in us.cells) == 5
    assert all(0 <= c.bin <= 7 for r in m.countries for c in r.cells)
    assert max(c.bin for r in m.countries for c in r.cells) == 7
    assert m.unknown_country == 1
    assert m.countries[0].code == "US"  # ordenado por total


def test_heatmap_folds_tail_into_others(db):
    for i in range(TOP_COUNTRIES + 3):
        code = f"{chr(65 + i // 26)}{chr(65 + i % 26)}"
        add(db, days_ago=1 + i, country=code, name=f"v{i}")
    db.commit()
    m = compute_metrics(db, "", "12m")
    assert len(m.countries) == TOP_COUNTRIES + 1
    assert m.countries[-1].is_other and m.countries[-1].name == "Otros 3 países"
    assert all(c.bin == 0 for c in m.countries[-1].cells)  # fuera de la escala


def test_sectors_with_others_and_unclassified(db):
    for i in range(TOP_SECTORS + 2):
        for _ in range(i + 1):
            add(db, days_ago=1, sector=f"Sector {i:02d}", name=f"s{i}-{_}")
    add(db, days_ago=1, sector=None, name="nosector")
    db.commit()
    m = compute_metrics(db, "", "12m")
    names = [s.name for s in m.sectors]
    assert names[0] == f"Sector {TOP_SECTORS + 1:02d}"  # el mayor primero
    assert names[-2] == "Otros 2 sectores" and names[-1] == "Sin clasificar"
    assert m.sectors[-1].muted and m.sectors[-2].muted and not m.sectors[0].muted
    assert m.sectors[0].pct == 100
    assert round(sum(s.share for s in m.sectors)) == 100


@pytest.mark.parametrize(("zone", "total"), [("chile", 2), ("latam", 3), ("", 8), ("bogus", 8)])
def test_zones(db, seeded, zone, total):
    assert compute_metrics(db, zone, "12m").kpis.total == total


def test_empty(db):
    m = compute_metrics(db, "", "12m")
    assert m.empty and m.kpis.total == 0 and len(m.months) == 12


# --- Vista ------------------------------------------------------------------------------------
@pytest.fixture
def user_client(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    return client


def test_metrics_are_public(client, seeded):
    resp = client.get("/empresas-vulneradas/metricas", follow_redirects=False)
    assert resp.status_code == 200 and "Tendencia mensual" in resp.text


def test_dashboard_renders(user_client, seeded):
    html = user_client.get("/empresas-vulneradas/metricas").text
    for text in (
        "Tendencia mensual",
        "Grupos más activos",
        "Latinoamérica por país",
        "Países por año",
        "Sectores de las empresas víctimas",
        "Víctimas publicadas",
        "Ver como tabla",
        "Sector más afectado",
    ):
        assert text in html
    assert 'class="viz-root' in html
    assert "<polyline" in html and "bar-w-" in html and "heat-" in html
    assert "data-tip-value" in html
    assert "/empresas-vulneradas?grupo=akira" in html
    # Drill-down al listado con los filtros correspondientes.
    assert "/empresas-vulneradas?pais=CL&amp;from=" in html
    assert "/empresas-vulneradas?sector=Healthcare" in html
    # Tabs entre listado y métricas.
    assert 'href="/empresas-vulneradas/metricas"' in user_client.get("/empresas-vulneradas").text
    # Sin estilos inline (CSP sin 'unsafe-inline').
    assert 'style="' not in html


def test_dashboard_htmx_partial(user_client, seeded):
    resp = user_client.get(
        "/empresas-vulneradas/metricas?zona=chile&periodo=24m",
        headers={"HX-Request": "true", "HX-Target": "metrics"},
    )
    assert resp.text.lstrip().startswith('<section id="metrics"')
    assert resp.headers["hx-push-url"] == "/empresas-vulneradas/metricas?zona=chile&periodo=24m"
    assert "&amp;zona=chile" in resp.text


def test_dashboard_escapes_untrusted_values(user_client, db):
    add(db, days_ago=1, sector="<img src=x onerror=alert(1)>", name="xss")
    db.commit()
    html = user_client.get("/empresas-vulneradas/metricas").text
    assert "<img src=x" not in html


def test_dashboard_empty_state(user_client):
    html = user_client.get("/empresas-vulneradas/metricas").text
    assert "ransomware-backfill" in html


def test_trend_line_and_monthly_delta(db, seeded):
    m = compute_metrics(db, "", "12m")
    t = m.trend
    assert len(t.line.split()) == 11  # meses completos
    assert len(t.partial.split()) == 2  # tramo al mes en curso
    assert t.area.startswith("M") and t.area.endswith("Z")
    xs = [float(p.split(",")[0]) for p in t.line.split()]
    assert xs == sorted(xs) and 0 < xs[0] < xs[-1] < 1000
    ys = [float(p.split(",")[1]) for p in (t.line + " " + t.partial).split()]
    assert all(0 <= y <= 100 for y in ys)
    assert t.last_complete is m.months[-2] and t.previous is m.months[-3]
    assert t.average == sum(b.count for b in m.months[:-1]) / 11
    assert all(0 < b.x_pct < 100 for b in m.months)


def test_groups_ranking(db, seeded):
    m = compute_metrics(db, "", "12m")
    assert m.groups_total == 4
    assert m.groups[0].name == "akira" and m.groups[0].count == 4 and m.groups[0].pct == 100
    assert [g.count for g in m.groups] == sorted((g.count for g in m.groups), reverse=True)


def test_latam_ranking_highlights_chile(db, seeded):
    m = compute_metrics(db, "", "12m")
    codes = [c.code for c in m.latam]
    assert codes == ["CL", "BR"] and "US" not in codes
    assert m.latam[0].highlight and not m.latam[1].highlight
    assert m.latam[0].flag == "🇨🇱"


def test_latam_hidden_for_chile_zone(user_client, seeded):
    html = user_client.get("/empresas-vulneradas/metricas?zona=chile").text
    assert "Latinoamérica por país" not in html and "Tendencia mensual" in html


def test_latam_share_is_over_region(db, seeded):
    m = compute_metrics(db, "", "12m")
    assert round(sum(c.share for c in m.latam)) == 100  # CL 2 + BR 1 sobre 3
