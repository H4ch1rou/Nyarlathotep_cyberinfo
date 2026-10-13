"""Vista, filtros, estado por usuario (sin IDOR) y escape de contenido no confiable."""

from datetime import timedelta

import pytest

from app.classify.classifier import apply_classification, build_classifier
from app.ingest.normalize import normalize_url
from app.ingest.sources import SourceConfig, sync_sources
from app.models import Article, UserArticleState, utcnow
from app.web.filters import ArticleFilters
from tests.conftest import csrf_for_session, login, make_user


@pytest.fixture
def data(db):
    sync_sources(
        db,
        [
            SourceConfig(
                id="alpha",
                name="Alpha News",
                site_url="https://alpha.example.com",
                feed_url="https://alpha.example.com/feed",
                language="en",
                type="news",
            ),
            SourceConfig(
                id="csirt",
                name="CSIRT",
                site_url="https://csirt.example.cl",
                feed_url="https://csirt.example.cl/alertas/",
                language="es",
                type="official_alert",
                region="chile",
                method="scrape",
                scrape={"list_selector": "div"},
            ),
        ],
    )
    clf = build_classifier(db)
    now = utcnow()
    specs = [
        ("alpha", "Ransomware gang hits hospital", "Encrypts files", 2),
        ("alpha", "Chrome zero-day exploited", "Fix for CVE-2026-1111", 30),
        ("csirt", "Alerta de phishing bancario", "Campaña fraudulenta en Chile", 0),
        ("alpha", "Old conference recap", "Speakers and talks", 24 * 40),
    ]
    arts = {}
    for i, (src, title, summary, hours) in enumerate(specs):
        url = f"https://{src}.example.com/a{i}"
        art = Article(
            source_id=src,
            title=title,
            url=url,
            url_normalized=normalize_url(url),
            summary=summary,
            published_at=now - timedelta(hours=hours),
            language="es" if src == "csirt" else "en",
            type="official_alert" if src == "csirt" else "news",
            region="chile" if src == "csirt" else "global",
        )
        db.add(art)
        db.flush()
        apply_classification(db, art, clf)
        arts[title.split()[0].lower()] = art
    db.commit()
    return arts


def titles(html: str, arts: dict) -> set[str]:
    return {k for k, a in arts.items() if a.title in html}


@pytest.fixture
def user_client(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    return client


def test_list_shows_articles(user_client, data):
    html = user_client.get("/").text
    assert titles(html, data) == {"ransomware", "chrome", "alerta", "old"}
    assert 'target="_blank"' in html and 'rel="noopener noreferrer"' in html


@pytest.mark.parametrize(
    ("qs", "expected"),
    [
        ("category=ransomware", {"ransomware"}),
        ("crit=critical", {"chrome"}),
        ("type=official_alert", {"alerta"}),
        ("region=chile", {"alerta"}),
        ("lang=es", {"alerta"}),
        ("source=csirt", {"alerta"}),
        ("range=7d", {"ransomware", "chrome", "alerta"}),
        ("range=today&crit=high", {"alerta"}),
        ("q=hospital", {"ransomware"}),
        ("q=hosp", {"ransomware"}),
        ("q=CVE-2026-1111", {"chrome"}),
        ("q=cve-2026-1111", {"chrome"}),
        ("category=ransomware&category=phishing", {"ransomware", "alerta"}),
        ("crit=normal&range=30d", {"ransomware"}),
    ],
)
def test_filters(user_client, data, qs, expected):
    assert titles(user_client.get(f"/?{qs}").text, data) == expected


def test_kev_filter(user_client, data, db):
    from app.models import CVE

    db.get(CVE, "CVE-2026-1111").in_kev = True
    db.commit()
    from app.ingest.pipeline import on_kev_changed

    on_kev_changed(db, {"CVE-2026-1111"})
    assert titles(user_client.get("/?kev=1").text, data) == {"chrome"}


def test_fts_query_injection_is_harmless(user_client, data):
    for q in ['"', "NEAR(", "title:*", "a OR b AND", "*", "' OR 1=1 --", "\\"]:
        assert user_client.get("/", params={"q": q}).status_code == 200


def test_invalid_filter_values_ignored(user_client, data):
    resp = user_client.get("/?crit=bogus&state=hack&sort=drop&page=-5&source=nope&from=x")
    assert resp.status_code == 200
    assert titles(resp.text, data) == {"ransomware", "chrome", "alerta", "old"}


def test_sort_by_criticality(user_client, data):
    html = user_client.get("/?sort=criticality").text
    assert html.index(data["chrome"].title) < html.index(data["ransomware"].title)


def _toggle(client, article_id, action):
    token = csrf_for_session(client)
    return client.post(
        f"/articles/{article_id}/state",
        data={"action": action},
        headers={"X-CSRF-Token": token, "HX-Request": "true"},
    )


def test_state_toggles_and_filters(user_client, data, db):
    rid = data["ransomware"].id
    assert _toggle(user_client, rid, "favorite").status_code == 200
    assert _open(user_client, data["chrome"].id).status_code == 200
    assert titles(user_client.get("/?state=favorites").text, data) == {"ransomware"}
    assert titles(user_client.get("/?state=read").text, data) == {"chrome"}
    # Por defecto: no leídas.
    assert "chrome" not in titles(user_client.get("/").text, data)
    assert titles(user_client.get("/?state=all").text, data) == {
        "ransomware",
        "chrome",
        "alerta",
        "old",
    }
    # Favorita es un toggle.
    _toggle(user_client, rid, "favorite")
    assert titles(user_client.get("/?state=favorites").text, data) == set()


def test_only_favorite_button_and_no_read_styling(user_client, data):
    html = _open(user_client, data["chrome"].id).text
    assert "✓ Leída" in html
    assert "opacity-60" not in html
    assert '"action": "read"' not in html and '"action": "dismiss"' not in html
    assert '"action": "favorite"' in html


@pytest.mark.parametrize("action", ["read", "dismiss"])
def test_removed_actions_rejected(user_client, data, action):
    assert _toggle(user_client, data["chrome"].id, action).status_code == 400


def test_dismissed_tab_removed_and_legacy_dismissed_visible(user_client, db, data):
    from app.models import User

    user = db.query(User).filter_by(email="ana@example.com").one()
    db.add(
        UserArticleState(
            user_id=user.id,
            article_id=data["old"].id,
            is_dismissed=True,
            is_read=False,
            is_favorite=False,
        )
    )
    db.commit()
    html = user_client.get("/").text
    assert "Descartadas" not in html
    assert "old" in titles(html, data)


def test_state_is_per_user(client, db, data):
    make_user(db, "ana@example.com")
    make_user(db, "beto@example.com")
    login(client, "ana@example.com")
    _toggle(client, data["ransomware"].id, "favorite")
    login(client, "beto@example.com")
    assert titles(client.get("/?state=favorites").text, data) == set()


def test_cannot_modify_other_users_state(client, db, data):
    """IDOR: no existe parámetro para elegir el usuario; los campos extra se ignoran."""
    ana = make_user(db, "ana@example.com")
    beto = make_user(db, "beto@example.com")
    login(client, "beto@example.com")
    token = csrf_for_session(client)
    resp = client.post(
        f"/articles/{data['ransomware'].id}/state",
        data={"action": "favorite", "user_id": str(ana.id)},
        headers={"X-CSRF-Token": token},
    )
    assert resp.status_code == 200
    db.expire_all()
    assert db.get(UserArticleState, (ana.id, data["ransomware"].id)) is None
    assert db.get(UserArticleState, (beto.id, data["ransomware"].id)).is_favorite


def test_state_requires_auth_and_csrf(client, db, data):
    resp = client.post(f"/articles/{data['ransomware'].id}/state", data={"action": "favorite"})
    assert resp.status_code in (303, 401, 403)
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    resp = client.post(f"/articles/{data['ransomware'].id}/state", data={"action": "favorite"})
    assert resp.status_code == 403


def test_state_invalid_action_and_missing_article(user_client, data):
    assert _toggle(user_client, data["ransomware"].id, "delete").status_code == 400
    assert _toggle(user_client, 999999, "favorite").status_code == 404


def test_htmx_partials_and_push_url(user_client, data):
    resp = user_client.get(
        "/?crit=critical&q=", headers={"HX-Request": "true", "HX-Target": "results"}
    )
    assert resp.text.lstrip().startswith('<section id="results"')
    assert resp.headers["hx-push-url"] == "/?crit=critical"


def test_infinite_scroll(user_client, data, monkeypatch):
    from app.settings import get_settings

    monkeypatch.setattr(get_settings(), "page_size", 2)
    html = user_client.get("/").text
    assert 'hx-trigger="revealed"' in html and "page=2" in html
    page2 = user_client.get("/?page=2", headers={"HX-Request": "true", "HX-Target": "load-more"})
    assert "<section" not in page2.text
    assert len(titles(page2.text, data)) == 2


def test_cluster_also_in(user_client, db, data):
    from app.classify.rules import DedupRules
    from app.dedup.cluster import assign_cluster

    other = Article(
        source_id="csirt",
        title="CSIRT: Chrome zero-day bajo explotación",
        url="https://csirt.example.cl/x",
        url_normalized="https://csirt.example.cl/x",
        summary="CVE-2026-1111",
        published_at=data["chrome"].published_at,
        language="es",
        type="official_alert",
    )
    db.add(other)
    db.flush()
    apply_classification(db, other, build_classifier(db))
    rules = DedupRules()
    assign_cluster(db, data["chrome"], rules)
    assign_cluster(db, other, rules)
    db.commit()
    html = user_client.get("/").text
    # Principal: la fuente oficial; el otro aparece en "También en".
    assert "También en: Alpha News" in html
    assert html.count(data["chrome"].title) == 1


def test_untrusted_content_is_escaped(user_client, db, data):
    art = data["old"]
    art.title = '<script>alert("t")</script><img src=x onerror=alert(1)>'
    art.summary = "<b>bold</b> & <svg onload=alert(2)>"
    art.url = "javascript:alert(document.cookie)"
    db.commit()
    html = user_client.get("/").text
    assert "<script>alert(" not in html
    assert "<img src=x" not in html and "<svg onload" not in html
    assert "&lt;script&gt;" in html
    assert 'href="javascript:' not in html


def test_filters_roundtrip_query_string():
    from starlette.datastructures import QueryParams

    params = QueryParams("source=a&source=b&crit=critical&kev=1&state=all&q=x&range=7d&page=3")
    f = ArticleFilters.from_params(params, {"a", "b"}, set())
    again = ArticleFilters.from_params(QueryParams(f.query_string()), {"a", "b"}, set())
    assert f == again
    assert "page" not in f.query_string(page=1)


# --- Lectura al abrir el link y fecha de lectura ------------------------------------------------
def _open(client, article_id):
    return client.post(
        f"/articles/{article_id}/read",
        headers={"X-CSRF-Token": csrf_for_session(client), "HX-Request": "true"},
    )


def test_title_link_marks_read_on_open(user_client, data):
    html = user_client.get("/").text
    assert f'data-mark-read="{data["ransomware"].id}"' in html


def test_open_marks_read_with_date_and_is_idempotent(user_client, db, data):
    rid = data["ransomware"].id
    resp = _open(user_client, rid)
    assert resp.status_code == 200 and "✓ Leída" in resp.text
    db.expire_all()
    state = db.query(UserArticleState).filter_by(article_id=rid).one()
    assert state.is_read and state.read_at is not None
    first = state.read_at
    _open(user_client, rid)
    db.expire_all()
    assert db.query(UserArticleState).filter_by(article_id=rid).one().read_at == first


def test_open_unknown_article_404(user_client, data):
    assert _open(user_client, 999999).status_code == 404


def _set_read(db, article, days_ago, user_email="ana@example.com"):
    from app.models import User

    user = db.query(User).filter_by(email=user_email).one()
    db.merge(
        UserArticleState(
            user_id=user.id,
            article_id=article.id,
            is_read=True,
            is_favorite=False,
            is_dismissed=False,
            read_at=utcnow() - timedelta(days=days_ago),
        )
    )
    db.commit()


def test_filter_read_by_read_date(user_client, db, data):
    _set_read(db, data["ransomware"], 0)
    _set_read(db, data["chrome"], 10)
    _set_read(db, data["old"], 40)
    assert titles(user_client.get("/?state=read").text, data) == {"ransomware", "chrome", "old"}
    assert titles(user_client.get("/?state=read&read_range=today").text, data) == {"ransomware"}
    assert titles(user_client.get("/?state=read&read_range=30d").text, data) == {
        "ransomware",
        "chrome",
    }
    # El filtro trabaja con fechas locales (DISPLAY_TIMEZONE), no UTC.
    from zoneinfo import ZoneInfo

    from app.settings import get_settings

    tz = ZoneInfo(get_settings().display_timezone)
    day = (utcnow() - timedelta(days=10)).astimezone(tz).date().isoformat()
    html = user_client.get(f"/?state=read&read_from={day}&read_to={day}").text
    assert titles(html, data) == {"chrome"}


def test_read_date_filter_ignored_outside_read_tab(user_client, db, data):
    _set_read(db, data["chrome"], 10)
    html = user_client.get("/?state=unread&read_range=today").text
    assert titles(html, data) == {"ransomware", "alerta", "old"}


def test_sort_by_read_date(user_client, db, data):
    _set_read(db, data["old"], 1)
    _set_read(db, data["ransomware"], 5)
    html = user_client.get("/?state=read&sort=read").text
    assert html.index(data["old"].title) < html.index(data["ransomware"].title)


def test_read_filters_roundtrip():
    from starlette.datastructures import QueryParams

    f = ArticleFilters.from_params(
        QueryParams("state=read&read_range=7d&read_from=2026-09-01&sort=read"), set(), set()
    )
    assert f.read_range == "7d" and f.sort == "read" and f.active_count == 1
    assert ArticleFilters.from_params(QueryParams(f.query_string()), set(), set()) == f


# --- Acceso público (sin cuenta) ---------------------------------------------------------------
def test_anonymous_sees_all_news_without_personal_actions(client, data):
    html = client.get("/").text
    assert titles(html, data) == {"ransomware", "chrome", "alerta", "old"}
    assert 'target="_blank" rel="noopener noreferrer"' in html
    assert "data-mark-read" not in html
    assert '"action": "favorite"' not in html
    assert 'name="state"' not in html and "Leídas recientemente" not in html
    assert 'data-persist="false"' in html


def test_anonymous_filters_work(client, data):
    assert titles(client.get("/?category=ransomware").text, data) == {"ransomware"}
    assert titles(client.get("/?q=CVE-2026-1111").text, data) == {"chrome"}


def test_anonymous_personal_state_params_ignored(client, data):
    for qs in ("state=favorites", "state=read", "state=read&read_range=today", "sort=read"):
        assert titles(client.get(f"/?{qs}").text, data) == {"ransomware", "chrome", "alerta", "old"}


def test_anonymous_cannot_change_state(client, data):
    from tests.conftest import csrf_from

    token = csrf_from(client.get("/login").text)
    for path in (f"/articles/{data['chrome'].id}/read", f"/articles/{data['chrome'].id}/state"):
        resp = client.post(
            path, data={"action": "favorite", "csrf_token": token}, follow_redirects=False
        )
        assert resp.status_code == 303 and resp.headers["location"] == "/login"
