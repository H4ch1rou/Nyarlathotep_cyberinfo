"""Tiempo real: broker, publisher, formato SSE y endpoint /stream/noticias contra un uvicorn real
(el streaming y las desconexiones no se pueden probar de forma fiable con TestClient)."""

import asyncio
import re
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.ingest.normalize import normalize_url
from app.ingest.sources import SourceConfig, sync_sources
from app.models import Article, utcnow
from app.realtime.broker import InMemoryBroker, NewArticles
from app.realtime.hub import ArticleChangeFeed, ConnectionLimiter, get_hub, reset_hub
from app.settings import get_settings
from app.web.routes.stream import _parse_event_id, format_event
from tests.conftest import PASSWORD, make_user


# --- Unidades ----------------------------------------------------------------------------------
def test_format_event_multiline_html():
    out = format_event("noticia", "<article>\n  <h2>x</h2>\r\n</article>", event_id=42)
    assert out == (
        "event: noticia\nid: 42\ndata: <article>\ndata:   <h2>x</h2>\ndata: </article>\n\n"
    )


@pytest.mark.parametrize(
    ("value", "expected"), [("12", 12), ("", None), (None, None), ("-1", None), ("1e3", None)]
)
def test_parse_event_id(value, expected):
    assert _parse_event_id(value) == expected
    assert _parse_event_id("9" * 40) is None


def test_broker_fanout_and_lag():
    async def scenario():
        broker = InMemoryBroker(queue_size=2)
        a, b = broker.subscribe(), broker.subscribe()
        await broker.publish(NewArticles(1))
        assert (await a.get(1)).max_id == 1 and (await b.get(1)).max_id == 1
        for i in range(3):  # la cola de `a` (tamaño 2) desborda
            await broker.publish(NewArticles(10 + i))
        assert a.lagged
        broker.unsubscribe(a)
        broker.unsubscribe(b)
        assert broker.subscriber_count == 0

    asyncio.run(scenario())


def test_feed_publishes_only_on_growth(db, monkeypatch):
    ids = iter([5, 5, 7])
    monkeypatch.setattr("app.realtime.hub.current_max_article_id", lambda: next(ids))

    async def scenario():
        broker = InMemoryBroker()
        sub = broker.subscribe()
        feed = ArticleChangeFeed(broker, poll_seconds=0.01)
        assert await feed.poll_once() is None  # primera vuelta: fija la base
        assert await feed.poll_once() is None  # sin cambios
        assert await feed.poll_once() == 7
        assert (await sub.get(1)).max_id == 7

    asyncio.run(scenario())


def test_connection_limiter():
    lim = ConnectionLimiter(2)
    assert lim.acquire(1) and lim.acquire(1) and not lim.acquire(1)
    assert lim.acquire(2)
    lim.release(1)
    assert lim.acquire(1)
    lim.release(1)
    lim.release(1)
    assert lim.count(1) == 0


def test_feed_template_has_sse_only_when_useful(client, db):
    from tests.conftest import login

    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    html = client.get("/?crit=critical").text
    assert 'hx-ext="sse"' in html
    assert 'sse-connect="/stream/noticias?crit=critical"' in html
    assert 'sse-swap="noticia"' in html and 'hx-swap="afterbegin"' in html
    assert "new-articles-pill" in html
    for qs in ("sort=criticality", "state=read", "state=favorites"):
        assert 'hx-ext="sse"' not in client.get(f"/?{qs}").text


# --- Integración contra uvicorn real --------------------------------------------------------
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sse_heartbeat_seconds", 0.5)
    monkeypatch.setattr(settings, "sse_poll_seconds", 0.1)
    monkeypatch.setattr(settings, "sse_max_connections_per_user", 2)
    reset_hub()
    from app.web.main import app

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="on",
            timeout_graceful_shutdown=1,
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started:
        assert time.time() < deadline, "uvicorn no arrancó"
        time.sleep(0.05)
    # El Host debe estar en ALLOWED_HOSTS de los tests (localhost).
    yield f"http://localhost:{port}"
    server.should_exit = True
    thread.join(10)
    reset_hub()


@pytest.fixture
def sources(db):
    def cfg(sid):
        return SourceConfig(
            id=sid,
            name=sid.capitalize(),
            site_url=f"https://{sid}.example.com",
            feed_url=f"https://{sid}.example.com/feed",
            language="en",
            type="news",
        )

    sync_sources(db, [cfg("alpha"), cfg("beta")])


def add_article(db, source: str, title: str) -> Article:
    url = f"https://{source}.example.com/a-{time.time_ns()}"
    art = Article(
        source_id=source,
        title=title,
        url=url,
        url_normalized=normalize_url(url),
        summary="Resumen",
        published_at=utcnow(),
        language="en",
        type="news",
    )
    db.add(art)
    db.commit()
    return art


def logged_client(base_url, db, email="ana@example.com") -> httpx.Client:
    make_user(db, email)
    client = httpx.Client(base_url=base_url, timeout=10)
    page = client.get("/login").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    resp = client.post("/login", data={"email": email, "password": PASSWORD, "csrf_token": token})
    assert resp.status_code in (200, 303)
    return client


class SSEReader:
    """Lee eventos SSE de una respuesta httpx en streaming."""

    def __init__(self, response: httpx.Response):
        self.lines = response.iter_lines()

    def next_event(self, timeout: float = 5.0) -> dict:
        event: dict = {}
        deadline = time.time() + timeout
        for line in self.lines:
            if time.time() > deadline:
                break
            if line == "":
                if event:
                    return event
                continue
            if line.startswith(":"):
                return {"comment": line[1:].strip()}
            field, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "data":
                event["data"] = event.get("data", "") + ("\n" if "data" in event else "") + value
            else:
                event[field] = value
        raise AssertionError("no llegó ningún evento a tiempo")

    def next_named(self, name: str, timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            ev = self.next_event(timeout)
            if ev.get("event") == name:
                return ev
        raise AssertionError(f"no llegó un evento {name!r}")


def _wait(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_stream_is_public_and_limited_per_ip(live_server, db, sources):
    client = httpx.Client(base_url=live_server, timeout=10)
    with (
        client.stream("GET", "/stream/noticias") as s1,
        client.stream("GET", "/stream/noticias") as s2,
    ):
        r1, r2 = SSEReader(s1), SSEReader(s2)
        r1.next_named("sync")
        r2.next_named("sync")
        art = add_article(db, "alpha", "Public live story")
        ev = r1.next_named("noticia")
        assert ev["id"] == str(art.id)
        # Visitante anónimo: sin botón de favorita ni registro de lectura.
        assert "data-mark-read" not in ev["data"] and '"action": "favorite"' not in ev["data"]
        assert client.get("/stream/noticias").status_code == 429  # límite por IP (2 en tests)


def test_stream_sync_heartbeat_and_new_article(live_server, db, sources):
    client = logged_client(live_server, db)
    with client.stream("GET", "/stream/noticias") as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers["cache-control"].startswith("no-cache")
        reader = SSEReader(resp)
        assert reader.next_event() == {"retry": "5000"}
        sync = reader.next_named("sync")
        assert sync["id"] == "0"
        assert reader.next_event(3) == {"comment": "ping"}  # heartbeat (0,5 s en tests)

        art = add_article(db, "alpha", "Live ransomware story")
        ev = reader.next_named("noticia")
        assert ev["id"] == str(art.id)
        assert f'id="article-{art.id}"' in ev["data"]
        assert "Live ransomware story" in ev["data"]
        assert ev["data"].lstrip().startswith("<article")


def test_stream_respects_filters(live_server, db, sources):
    client = logged_client(live_server, db)
    with client.stream("GET", "/stream/noticias?source=beta") as resp:
        reader = SSEReader(resp)
        reader.next_named("sync")
        add_article(db, "alpha", "Should not arrive")
        beta = add_article(db, "beta", "Beta only story")
        ev = reader.next_named("noticia")
        assert ev["id"] == str(beta.id) and "Should not arrive" not in ev["data"]


def test_stream_escapes_untrusted_content(live_server, db, sources):
    client = logged_client(live_server, db)
    with client.stream("GET", "/stream/noticias") as resp:
        reader = SSEReader(resp)
        reader.next_named("sync")
        add_article(db, "alpha", '<script>alert("x")</script> XSS title')
        ev = reader.next_named("noticia")
        assert "<script>alert" not in ev["data"] and "&lt;script&gt;" in ev["data"]


@pytest.mark.parametrize("via", ["header", "query"])
def test_reconnect_replays_missed_articles(live_server, db, sources, via):
    client = logged_client(live_server, db)
    first = add_article(db, "alpha", "Missed one")
    second = add_article(db, "beta", "Missed two")
    headers, url = {}, "/stream/noticias"
    if via == "header":
        headers["Last-Event-ID"] = str(first.id - 1)
    else:
        url += f"?last_event_id={first.id - 1}"
    with client.stream("GET", url, headers=headers) as resp:
        reader = SSEReader(resp)
        assert reader.next_named("sync")["id"] == str(first.id - 1)
        got = [reader.next_named("noticia")["id"], reader.next_named("noticia")["id"]]
        assert got == [str(first.id), str(second.id)]  # en orden ascendente


def test_connection_limit_and_cleanup(live_server, db, sources):
    client = logged_client(live_server, db)
    hub = get_hub()
    with (
        client.stream("GET", "/stream/noticias") as s1,
        client.stream("GET", "/stream/noticias") as s2,
    ):
        # Los readers deben seguir vivos: al recolectarse, httpx cierra la conexión.
        r1, r2 = SSEReader(s1), SSEReader(s2)
        r1.next_named("sync")
        r2.next_named("sync")
        third = client.get("/stream/noticias")
        assert third.status_code == 429
    # Al cerrar ambas conexiones se liberan los cupos y las suscripciones.
    assert _wait(lambda: hub.broker.subscriber_count == 0)
    assert _wait(lambda: not hub.limiter._counts)
    with client.stream("GET", "/stream/noticias") as s3:
        assert s3.status_code == 200
        SSEReader(s3).next_named("sync")


def test_limit_is_per_user(live_server, db, sources):
    ana = logged_client(live_server, db, "ana@example.com")
    beto = logged_client(live_server, db, "beto@example.com")
    with ana.stream("GET", "/stream/noticias") as a1, ana.stream("GET", "/stream/noticias") as a2:
        r1, r2 = SSEReader(a1), SSEReader(a2)
        r1.next_named("sync")
        r2.next_named("sync")
        assert ana.get("/stream/noticias").status_code == 429
        with beto.stream("GET", "/stream/noticias") as b1:
            assert b1.status_code == 200
            SSEReader(b1).next_named("sync")
