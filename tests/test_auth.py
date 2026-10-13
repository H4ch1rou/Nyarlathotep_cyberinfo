from app.models import UserSession
from tests.conftest import PASSWORD, csrf_for_session, csrf_from, login, make_user


def test_login_ok_sets_secure_cookie_flags(client, db):
    make_user(db, "ana@example.com")
    resp = login(client, "ana@example.com")
    assert resp.status_code == 303
    cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert client.get("/").status_code == 200


def test_login_wrong_password_generic_error(client, db):
    make_user(db, "ana@example.com")
    resp = login(client, "ana@example.com", "incorrecta")
    assert resp.status_code == 401
    assert "Credenciales inválidas" in resp.text
    resp = login(client, "noexiste@example.com", "x")
    assert resp.status_code == 401
    assert "Credenciales inválidas" in resp.text


def test_inactive_user_cannot_login(client, db):
    make_user(db, "off@example.com", active=False)
    assert login(client, "off@example.com").status_code == 401


def test_login_requires_csrf(client, db):
    make_user(db, "ana@example.com")
    client.get("/login")
    resp = client.post("/login", data={"email": "ana@example.com", "password": PASSWORD})
    assert resp.status_code == 403


def test_lockout_after_failed_attempts(client, db):
    make_user(db, "ana@example.com")
    for _ in range(5):
        login(client, "ana@example.com", "mala")
    # Ni siquiera la contraseña correcta pasa durante el bloqueo.
    resp = login(client, "ana@example.com")
    assert resp.status_code == 429


def test_session_rotates_on_login(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    first = client.cookies.get("cyberinfo_session")
    login(client, "ana@example.com")
    second = client.cookies.get("cyberinfo_session")
    assert first and second and first != second
    db.expire_all()
    assert db.query(UserSession).count() == 1


def test_logout_destroys_session(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    token = csrf_for_session(client)
    resp = client.post("/logout", data={"csrf_token": token}, follow_redirects=False)
    assert resp.status_code == 303
    assert db.query(UserSession).count() == 0
    # La lectura es pública: tras salir se sigue viendo el sitio, pero sin sesión.
    html = client.get("/").text
    assert "Ingresar" in html and "Salir" not in html
    assert client.get("/account/password", follow_redirects=False).status_code == 303


def test_anonymous_can_read_but_not_administer(client):
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 200
    assert 'href="/login"' in resp.text and "Salir" not in resp.text
    assert "/admin/sources" not in resp.text
    resp = client.get("/admin/sources", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/login"


def test_htmx_anonymous_gets_hx_redirect(client):
    resp = client.get("/admin/sources", headers={"HX-Request": "true"}, follow_redirects=False)
    assert resp.status_code == 401
    assert resp.headers["hx-redirect"] == "/login"


def test_security_headers(client):
    resp = client.get("/login")
    csp = resp.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert "referrer-policy" in resp.headers


def test_theme_preference_saved(client, db):
    user = make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    token = csrf_for_session(client)
    resp = client.post("/prefs/theme", data={"theme": "dark"}, headers={"X-CSRF-Token": token})
    assert resp.status_code == 204
    db.expire_all()
    assert db.get(type(user), user.id).theme == "dark"
    assert 'class="dark"' in client.get("/").text


def test_csrf_token_is_session_bound(client, db):
    make_user(db, "ana@example.com")
    anon_token = csrf_from(client.get("/login").text)
    login(client, "ana@example.com")
    resp = client.post("/prefs/theme", data={"theme": "dark", "csrf_token": anon_token})
    assert resp.status_code == 403
