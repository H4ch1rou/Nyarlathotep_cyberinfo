"""Fixtures comunes. Cada test usa una BD SQLite temporal; nunca se accede a la red."""

import os
import re
import tempfile
from pathlib import Path

# Configuración antes de importar la app (get_settings está cacheado).
_TMP = Path(tempfile.mkdtemp(prefix="cyberinfo-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["COOKIE_SECURE"] = "false"
os.environ["ENVIRONMENT"] = "test"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["HTTP_MIN_DOMAIN_INTERVAL"] = "0"
os.environ["HTTP_USE_SYSTEM_TRUST"] = "false"
os.environ["ALLOWED_HOSTS"] = '["testserver", "localhost"]'

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import User  # noqa: E402
from app.security.passwords import hash_password  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
PASSWORD = "Sup3r-Secreta-Test"


@pytest.fixture(scope="session", autouse=True)
def _schema():
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    cfg.attributes["configure_logger"] = False
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def _clean_db():
    yield
    with SessionLocal() as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(delete(table))
        db.commit()


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


def make_user(db, email="user@example.com", role="user", active=True) -> User:
    user = User(
        email=email,
        name=email.split("@")[0],
        password_hash=hash_password(PASSWORD),
        role=role,
        is_active=active,
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def client():
    from app.web.main import app

    with TestClient(app) as c:
        yield c


_CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def csrf_from(html: str) -> str:
    m = _CSRF_RE.search(html)
    assert m, "no se encontró token CSRF en la página"
    return m.group(1)


def login(client: TestClient, email: str, password: str = PASSWORD):
    page = client.get("/login")
    token = csrf_from(page.text)
    return client.post(
        "/login",
        data={"email": email, "password": password, "csrf_token": token},
        follow_redirects=False,
    )


def csrf_for_session(client: TestClient) -> str:
    """Token CSRF de la sesión autenticada actual (leído del formulario de logout)."""
    return csrf_from(client.get("/").text)
