"""Panel admin: autorización por rol, gestión de usuarios, cola de ingesta y semáforo."""

import re
from datetime import timedelta

import pytest

from app.ingest.sources import SourceConfig, sync_sources
from app.models import IngestRequest, Source, User, UserSession, utcnow
from app.web.routes.admin import source_health
from tests.conftest import PASSWORD, csrf_for_session, login, make_user

ADMIN_GETS = ["/admin/sources", "/admin/users", "/admin/ingest/status"]
ADMIN_POSTS = [
    "/admin/ingest",
    "/admin/users",
    "/admin/users/1/active",
    "/admin/users/1/role",
    "/admin/users/1/reset-password",
]


@pytest.fixture
def admin_client(client, db):
    make_user(db, "admin@example.com", role="admin")
    login(client, "admin@example.com")
    return client


def post(client, url, data=None):
    return client.post(url, data=data or {}, headers={"X-CSRF-Token": csrf_for_session(client)})


@pytest.mark.parametrize("url", ADMIN_GETS)
def test_regular_user_gets_403(client, db, url):
    make_user(db, "user@example.com")
    login(client, "user@example.com")
    assert client.get(url).status_code == 403


@pytest.mark.parametrize("url", ADMIN_POSTS)
def test_regular_user_cannot_post_admin(client, db, url):
    make_user(db, "user@example.com")
    login(client, "user@example.com")
    assert post(client, url, {"role": "admin"}).status_code == 403
    assert db.query(IngestRequest).count() == 0


@pytest.mark.parametrize("url", ADMIN_GETS)
def test_anonymous_redirected(client, url):
    assert client.get(url, follow_redirects=False).status_code == 303


def test_admin_menu_hidden_for_users(client, db):
    make_user(db, "user@example.com")
    login(client, "user@example.com")
    assert "/admin/sources" not in client.get("/").text


def test_sources_panel(admin_client, db):
    sync_sources(
        db,
        [
            SourceConfig(
                id="alpha",
                name="Alpha <b>News</b>",
                site_url="https://alpha.example.com",
                feed_url="https://alpha.example.com/feed",
                language="en",
                type="news",
            )
        ],
    )
    src = db.get(Source, "alpha")
    src.last_fetch_at = utcnow()
    src.consecutive_failures = 1
    src.last_error = "<script>alert(1)</script>"
    src.last_success_at = utcnow()
    db.commit()
    html = admin_client.get("/admin/sources").text
    assert "Alpha &lt;b&gt;News&lt;/b&gt;" in html
    assert "<script>alert(1)" not in html
    assert "bg-amber-400" in html
    logs = admin_client.get("/admin/sources/alpha/logs")
    assert logs.status_code == 200


def test_source_health_rules():
    now = utcnow()
    s = Source(id="x", enabled=True, consecutive_failures=0, last_fetch_at=now, last_success_at=now)
    assert source_health(s) == "green"
    s.consecutive_failures = 2
    assert source_health(s) == "yellow"
    s.consecutive_failures = 3
    assert source_health(s) == "red"
    s.consecutive_failures = 0
    s.last_success_at = now - timedelta(hours=25)
    assert source_health(s) == "red"
    s.enabled = False
    assert source_health(s) == "gray"
    assert source_health(Source(id="y", enabled=True, last_fetch_at=None)) == "none"


def test_ingest_now_enqueues_once(admin_client, db):
    resp = post(admin_client, "/admin/ingest")
    assert resp.status_code == 200 and "En cola" in resp.text
    assert 'hx-trigger="every 5s"' in resp.text
    post(admin_client, "/admin/ingest")
    assert db.query(IngestRequest).count() == 1


def test_worker_claims_queued_request(admin_client, db, monkeypatch):
    from app import worker

    calls = []
    monkeypatch.setattr(worker, "run_ingest", lambda: calls.append(1))
    post(admin_client, "/admin/ingest")
    worker.job_ingest_queue()
    db.expire_all()
    req = db.query(IngestRequest).one()
    assert calls == [1] and req.status == "done" and req.finished_at
    worker.job_ingest_queue()
    assert calls == [1]


def test_create_user_and_validation(admin_client, db):
    resp = post(
        admin_client,
        "/admin/users",
        {"email": "New@Example.com", "name": "Nuevo", "role": "user", "password": "corta"},
    )
    assert resp.status_code == 400 and "12 caracteres" in resp.text
    resp = post(
        admin_client,
        "/admin/users",
        {"email": "New@Example.com", "name": "Nuevo", "role": "root", "password": PASSWORD},
    )
    assert resp.status_code == 400
    resp = post(
        admin_client,
        "/admin/users",
        {"email": "New@Example.com", "name": "Nuevo", "role": "user", "password": PASSWORD},
    )
    assert resp.status_code == 200
    user = db.query(User).filter_by(email="new@example.com").one()
    assert user.role == "user" and user.password_hash.startswith("$argon2")
    resp = post(
        admin_client,
        "/admin/users",
        {"email": "new@example.com", "name": "Otro", "role": "user", "password": PASSWORD},
    )
    assert resp.status_code == 400 and "Ya existe" in resp.text


def test_deactivate_user_kills_sessions(client, db):
    admin = make_user(db, "admin@example.com", role="admin")
    target = make_user(db, "user@example.com")
    login(client, "user@example.com")
    assert db.query(UserSession).filter_by(user_id=target.id).count() == 1
    login(client, "admin@example.com")
    resp = post(client, f"/admin/users/{target.id}/active")
    assert resp.status_code == 200
    db.expire_all()
    assert not db.get(User, target.id).is_active
    assert db.query(UserSession).filter_by(user_id=target.id).count() == 0
    # Un admin no puede desactivarse a sí mismo.
    assert post(client, f"/admin/users/{admin.id}/active").status_code == 400


def test_role_changes_and_last_admin_protection(admin_client, db):
    me = db.query(User).filter_by(email="admin@example.com").one()
    other = make_user(db, "user@example.com")
    assert post(admin_client, f"/admin/users/{other.id}/role", {"role": "admin"}).status_code == 200
    db.expire_all()
    assert db.get(User, other.id).role == "admin"
    assert post(admin_client, f"/admin/users/{me.id}/role", {"role": "user"}).status_code == 400
    assert post(admin_client, f"/admin/users/{other.id}/role", {"role": "x"}).status_code == 400
    assert post(admin_client, "/admin/users/9999/role", {"role": "user"}).status_code == 404


def test_reset_password(client, db):
    make_user(db, "admin@example.com", role="admin")
    target = make_user(db, "user@example.com")
    login(client, "admin@example.com")
    resp = post(client, f"/admin/users/{target.id}/reset-password")
    temp = re.search(r"select-all[^>]*>([^<]+)</code>", resp.text).group(1)
    assert len(temp) >= 12
    other = type(client)(client.app)
    assert login(other, "user@example.com").status_code == 401
    assert login(other, "user@example.com", temp).status_code == 303


def test_change_own_password(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    data = {"current": "mala", "new": "Nueva-Clave-2026", "confirm": "Nueva-Clave-2026"}
    assert post(client, "/account/password", data).status_code == 400
    data["current"] = PASSWORD
    data["confirm"] = "otra"
    assert post(client, "/account/password", data).status_code == 400
    data["confirm"] = "Nueva-Clave-2026"
    resp = client.post(
        "/account/password",
        data=data,
        headers={"X-CSRF-Token": csrf_for_session(client)},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert client.get("/").status_code == 200  # sigue logueado con la sesión nueva
    other = type(client)(client.app)
    assert login(other, "ana@example.com", "Nueva-Clave-2026").status_code == 303
