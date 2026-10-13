"""Controles transversales: CSRF en todas las rutas que cambian estado, cabeceras, límites,
expiración de sesión y ausencia de salidas sin escapar en plantillas."""

import re
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute

from app.models import UserSession, utcnow
from app.settings import BASE_DIR, Settings
from app.web.main import app, insecure_config_warnings
from tests.conftest import csrf_for_session, login, make_user

STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}


def _walk(routes):
    for route in routes:
        # FastAPI recientes envuelven los routers incluidos (_IncludedRouter).
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _walk(inner.routes)
        else:
            yield route


def mutating_routes():
    for route in _walk(app.routes):
        if isinstance(route, APIRoute) and route.methods & STATE_CHANGING:
            path = re.sub(r"\{[^}]+\}", "1", route.path)
            for method in route.methods & STATE_CHANGING:
                yield method, path


@pytest.mark.parametrize(("method", "path"), sorted(set(mutating_routes())))
def test_every_mutating_route_requires_csrf(client, db, method, path):
    make_user(db, "admin@example.com", role="admin")
    login(client, "admin@example.com")
    resp = client.request(method, path, data={"x": "1"}, follow_redirects=False)
    assert resp.status_code == 403, f"{method} {path} no exige CSRF"


def test_there_are_mutating_routes():
    assert len(list(mutating_routes())) >= 8


def test_cross_origin_post_rejected_even_with_token(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    token = csrf_for_session(client)
    resp = client.post(
        "/prefs/theme",
        data={"theme": "dark"},
        headers={"X-CSRF-Token": token, "Origin": "https://evil.example"},
    )
    assert resp.status_code == 403


def test_untrusted_host_rejected(client):
    assert client.get("/login", headers={"Host": "evil.example"}).status_code == 400


def test_body_size_limit(client):
    resp = client.post(
        "/login",
        content=b"a" * (70 * 1024),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == 413


@pytest.mark.parametrize("path", ["/login", "/static/app.js"])
def test_headers_everywhere(client, path):
    resp = client.get(path)
    assert "default-src 'self'" in resp.headers["content-security-policy"]
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_htmx_partial_has_headers(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    resp = client.get("/", headers={"HX-Request": "true", "HX-Target": "results"})
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["cache-control"] == "no-store"


def test_session_idle_expiration(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    sess = db.query(UserSession).one()
    sess.last_seen_at = utcnow() - timedelta(hours=10)
    db.commit()
    assert client.get("/account/password", follow_redirects=False).status_code == 303
    assert db.query(UserSession).count() == 0


def test_session_absolute_expiration(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    sess = db.query(UserSession).one()
    sess.created_at = utcnow() - timedelta(days=30)
    db.commit()
    assert client.get("/account/password", follow_redirects=False).status_code == 303


def test_forged_session_cookie_rejected(client, db):
    make_user(db, "ana@example.com")
    client.cookies.set("cyberinfo_session", "x" * 43)
    assert client.get("/account/password", follow_redirects=False).status_code == 303


def test_session_token_not_stored_in_clear(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    token = client.cookies.get("cyberinfo_session")
    assert db.query(UserSession).filter(UserSession.id == token).count() == 0


def test_templates_never_disable_escaping():
    for tpl in (BASE_DIR / "app" / "web" / "templates").rglob("*.html"):
        text = tpl.read_text(encoding="utf-8")
        assert not re.search(r"\|\s*safe\b", text), f"{tpl.name} usa |safe"
        assert "autoescape false" not in text, f"{tpl.name} desactiva autoescape"


def test_links_open_safely():
    for tpl in (BASE_DIR / "app" / "web" / "templates").rglob("*.html"):
        for tag in re.findall(r"<a\b[^>]*>", tpl.read_text(encoding="utf-8")):
            if 'target="_blank"' in tag:
                assert 'rel="noopener noreferrer"' in tag, f"{tpl.name}: {tag}"


def test_insecure_config_warnings():
    bad = Settings(
        environment="production", cookie_secure=False, dev_tailwind_cdn=True, allowed_hosts=["*"]
    )
    assert len(insecure_config_warnings(bad)) == 2
    good = Settings(environment="production", cookie_secure=True, allowed_hosts=["x.example"])
    assert insecure_config_warnings(good) == []
