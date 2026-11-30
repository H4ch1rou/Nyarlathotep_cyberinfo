"""Integración ransomware.live: normalización (sin .onion ni datos filtrados), upsert
deduplicado, cliente con rate limit/caché/backoff, job del worker y sección web."""

import json
from datetime import timedelta

import httpx
import pytest
from pydantic import SecretStr

from app.ingest.http import FetchError, HostPolicy, SafeFetcher
from app.models import AppState, RansomwareVictim, utcnow
from app.ransomware import ingest
from app.ransomware.client import RansomwareLiveClient, RateLimited, backoff_until
from app.ransomware.countries import country_name, flag
from app.ransomware.normalize import extract_domain, parse_victim
from app.settings import get_settings
from tests.conftest import FIXTURES, login, make_user

RECORDS = json.loads((FIXTURES / "ransomware_recent.json").read_text(encoding="utf-8"))


# --- Normalización --------------------------------------------------------------------------
def test_parse_keeps_only_public_metadata():
    v = parse_victim(RECORDS[0])
    assert v.name == "ACME WIDGETS GROUP - acmewidgets.example"
    assert v.group_name == "krybit"
    assert v.country_code == "US" and v.country_name == "Estados Unidos"
    assert v.sector == "Manufacturing"
    assert v.domain == "acmewidgets.example"
    assert v.source_url.startswith("https://www.ransomware.live/id/")
    assert v.published_at.isoformat().startswith("2026-10-01T14:59:58")
    assert v.attack_date.date().isoformat() == "2026-09-30"
    # Nada de .onion, URLs del grupo, capturas, rescate ni tamaño de datos.
    dumped = json.dumps(v.__dict__, default=str)
    for forbidden in (".onion", "images.ransomware.live", "500000", "120 GB", "<script"):
        assert forbidden not in dumped
    assert not hasattr(v, "claim_url") and not hasattr(v, "screenshot")


def test_parse_edge_cases():
    chile = parse_victim(RECORDS[1])
    assert chile.domain == "municipalidad-ejemplo.cl" and chile.country_name == "Chile"
    assert chile.attack_date is None  # mismo día que la publicación
    brasil = parse_victim(RECORDS[2])
    assert brasil.sector is None and brasil.domain is None and brasil.description == ""
    clinic = parse_victim(RECORDS[3])
    assert clinic.country_code is None and clinic.domain is None  # .onion descartado
    assert parse_victim(RECORDS[4]) is None  # ficha fuera de ransomware.live
    assert parse_victim(RECORDS[5]) is None  # sin grupo ni fecha
    assert parse_victim("no es un dict") is None


def test_pro_format_builds_ficha_from_id():
    v = parse_victim(
        {
            "victim": "Pro Corp",
            "group": "LockBit5",
            "discovered": "2026-09-01T00:00:00Z",
            "country": "es",
            "website": "https://www.procorp.example/",
            "id": "UHJvIENvcnBAbG9ja2JpdDU=",
        }
    )
    assert v.source_url == "https://www.ransomware.live/id/UHJvIENvcnBAbG9ja2JpdDU="
    assert v.domain == "procorp.example" and v.group_name == "lockbit5"
    assert v.country_name == "España"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("ACME - acme.com", "acme.com"),
        (" www.dynamicos.co.uk", "dynamicos.co.uk"),
        ("https://sub.example.org/path", "sub.example.org"),
        ("hidden.onion", None),
        ("Dr. Smith Clinic", None),
        ("", None),
    ],
)
def test_extract_domain(value, expected):
    assert extract_domain(value) == expected


def test_countries():
    assert flag("CL") == "🇨🇱" and flag(None) == "🏳️" and flag("ZZ") == "🏳️"
    assert country_name("KR") == "Corea del Sur" and country_name("xx") is None


def test_dedup_key_is_normalized():
    a = parse_victim({**RECORDS[1], "victim": "MUNICIPALIDAD DE EJEMPLO", "group": "Akira"})
    b = parse_victim(RECORDS[1])
    assert a.dedup_key == b.dedup_key


# --- Upsert --------------------------------------------------------------------------------
def test_process_inserts_and_updates_without_duplicates(db):
    result = ingest.process_records(db, RECORDS)
    assert (result.received, result.created, result.invalid) == (6, 4, 2)
    assert db.query(RansomwareVictim).count() == 4
    again = ingest.process_records(db, RECORDS)
    assert again.created == 0 and again.updated == 0
    changed = [{**RECORDS[1], "activity": "Public Sector", "description": "Nueva info"}]
    upd = ingest.process_records(db, changed)
    assert upd.created == 0 and upd.updated == 1
    row = db.query(RansomwareVictim).filter_by(group_name="akira").one()
    assert row.sector == "Public Sector" and row.description == "Nueva info"
    assert row.updated_at >= row.ingested_at
    # Si la fuente deja de enviar un dato no se borra el que ya teníamos.
    ingest.process_records(db, [{**RECORDS[1], "activity": "", "description": ""}])
    db.refresh(row)
    assert row.sector == "Public Sector"


# --- Cliente: rate limit, caché, backoff, API key ---------------------------------------------
class Recorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        status, body = self.responses.pop(0)
        return httpx.Response(status, content=body if isinstance(body, bytes) else body.encode())


def make_client(db, recorder, monkeypatch, api_key=""):
    settings = get_settings()
    monkeypatch.setattr(settings, "ransomware_live_api_key", SecretStr(api_key))
    base = settings.ransomware_live_pro_base_url if api_key else settings.ransomware_live_base_url
    fetcher = SafeFetcher(
        HostPolicy.from_urls([base]),
        transport=httpx.MockTransport(recorder),
        resolver=lambda host, port: "93.184.216.34",
    )
    return RansomwareLiveClient(db, settings, fetcher=fetcher)


def _age_last_call(db, endpoint, seconds=120):
    row = db.get(AppState, f"rwlive:last_call:{endpoint}")
    row.value = (utcnow() - timedelta(seconds=seconds)).isoformat()
    db.commit()


def test_client_v2_rate_limit_and_cache(db, monkeypatch):
    payload = json.dumps(RECORDS)
    rec = Recorder([(200, payload), (200, payload)])
    client = make_client(db, rec, monkeypatch)
    first = client.recent_victims()
    assert first.changed and len(first.records) == 6
    req = rec.requests[0]
    assert str(req.url) == "https://api.ransomware.live/v2/recentvictims"
    assert req.headers["user-agent"].startswith("Nyarlathotep_cyberinfo")
    assert "x-api-key" not in req.headers
    with pytest.raises(RateLimited):  # < 65 s desde la última llamada al endpoint
        client.recent_victims()
    assert len(rec.requests) == 1
    _age_last_call(db, "/recentvictims")
    second = client.recent_victims()
    assert not second.changed  # mismo payload → caché, no se reprocesa


def test_client_pro_uses_api_key(db, monkeypatch):
    rec = Recorder([(200, json.dumps(RECORDS[:1]))])
    client = make_client(db, rec, monkeypatch, api_key="secret-key")
    client.recent_victims()
    req = rec.requests[0]
    assert str(req.url) == "https://api-pro.ransomware.live/victims/recent"
    assert req.headers["x-api-key"] == "secret-key"


@pytest.mark.parametrize("status", [429, 500, 503])
def test_client_exponential_backoff(db, monkeypatch, status):
    rec = Recorder([(status, "err"), (status, "err"), (200, "[]")])
    client = make_client(db, rec, monkeypatch)
    with pytest.raises(FetchError):
        client.recent_victims()
    first = backoff_until(db)
    assert first is not None
    assert timedelta(minutes=4) < first - utcnow() <= timedelta(minutes=5)
    with pytest.raises(RateLimited):  # en backoff: ni siquiera se llama
        client.recent_victims()
    assert len(rec.requests) == 1
    # Segundo fallo: el backoff se duplica.
    db.get(AppState, "rwlive:backoff_until").value = None
    db.commit()
    _age_last_call(db, "/recentvictims")
    with pytest.raises(FetchError):
        client.recent_victims()
    assert timedelta(minutes=9) < backoff_until(db) - utcnow() <= timedelta(minutes=10)
    # Un éxito reinicia el contador.
    db.get(AppState, "rwlive:backoff_until").value = None
    db.commit()
    _age_last_call(db, "/recentvictims")
    client.recent_victims()
    assert backoff_until(db) is None and db.get(AppState, "rwlive:failures").value == "0"


def test_client_404_does_not_backoff(db, monkeypatch):
    client = make_client(db, Recorder([(404, "nf")]), monkeypatch)
    with pytest.raises(FetchError):
        client.recent_victims()
    assert backoff_until(db) is None


def test_client_rejects_non_json(db, monkeypatch):
    client = make_client(db, Recorder([(200, "<html>")]), monkeypatch)
    with pytest.raises(FetchError):
        client.recent_victims()


# --- Job del worker ---------------------------------------------------------------------------
class FakeClient:
    calls = 0
    payload = RECORDS
    changed = True

    def __init__(self, db):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def recent_victims(self):
        FakeClient.calls += 1
        from app.ransomware.client import ApiResult

        return ApiResult(records=FakeClient.payload, changed=FakeClient.changed)


def test_job_respects_interval_and_force(db):
    FakeClient.calls = 0
    r1 = ingest.run_ransomware_ingest(client_factory=FakeClient)
    assert r1.status == "ok" and r1.created == 4
    assert ingest.run_ransomware_ingest(client_factory=FakeClient).status == "skipped"
    assert FakeClient.calls == 1
    FakeClient.changed = False
    try:
        r3 = ingest.run_ransomware_ingest(force=True, client_factory=FakeClient)
    finally:
        FakeClient.changed = True
    assert r3.status == "not_modified" and FakeClient.calls == 2
    status = ingest.load_status(db)
    assert status["status"] == "not_modified"


def test_job_disabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "ransomware_live_enabled", False)
    assert ingest.run_ransomware_ingest(client_factory=FakeClient).status == "disabled"


def test_worker_schedules_ransomware_job():
    from app import worker

    sched = worker.build_scheduler()
    assert sched.get_job("ransomware") is not None


# --- Sección web ----------------------------------------------------------------------------
@pytest.fixture
def victims(db):
    ingest.process_records(db, RECORDS)
    return {v.group_name: v for v in db.query(RansomwareVictim)}


@pytest.fixture
def user_client(client, db):
    make_user(db, "ana@example.com")
    login(client, "ana@example.com")
    return client


def names(html, victims):
    return {g for g, v in victims.items() if v.name in html}


def test_menu_has_section(user_client):
    html = user_client.get("/").text
    assert 'href="/empresas-vulneradas"' in html and "Empresas vulneradas" in html


def test_section_is_public(client, victims):
    resp = client.get("/empresas-vulneradas", follow_redirects=False)
    assert resp.status_code == 200 and "Reportado por akira" in resp.text


def test_list_and_card_link(user_client, victims):
    html = user_client.get("/empresas-vulneradas").text
    assert names(html, victims) == {"krybit", "akira", "qilin", "lockbit5"}
    assert "Reportado por akira" in html and "🇨🇱" in html and "Chile" in html
    v = victims["akira"]
    assert f'href="{v.source_url}" target="_blank" rel="noopener noreferrer"' in html
    assert ".onion" not in html and "images.ransomware.live" not in html


@pytest.mark.parametrize(
    ("qs", "expected"),
    [
        ("zona=chile", {"akira"}),
        ("zona=latam", {"akira", "qilin"}),
        ("pais=US", {"krybit"}),
        ("pais=US&pais=BR", {"krybit", "qilin"}),
        ("sector=Healthcare", {"lockbit5"}),
        ("grupo=qilin", {"qilin"}),
        ("q=acmewidgets", {"krybit"}),
        ("q=%25", set()),
        ("from=2026-09-29&to=2026-09-30", {"akira"}),
        ("pais=ZZ&sector=nope&grupo=nope&range=bogus", {"krybit", "akira", "qilin", "lockbit5"}),
    ],
)
def test_filters(user_client, victims, qs, expected):
    assert names(user_client.get(f"/empresas-vulneradas?{qs}").text, victims) == expected


def test_range_filter(user_client, db, victims):
    victims["krybit"].published_at = utcnow() - timedelta(hours=1)
    victims["qilin"].published_at = utcnow() - timedelta(days=20)
    db.commit()
    assert names(user_client.get("/empresas-vulneradas?range=today").text, victims) >= {"krybit"}
    assert "qilin" not in names(user_client.get("/empresas-vulneradas?range=7d").text, victims)


def test_htmx_partial_and_push_url(user_client, victims):
    resp = user_client.get(
        "/empresas-vulneradas?zona=chile&q=",
        headers={"HX-Request": "true", "HX-Target": "victim-results"},
    )
    assert resp.text.lstrip().startswith('<section id="victim-results"')
    assert resp.headers["hx-push-url"] == "/empresas-vulneradas?zona=chile"


def test_untrusted_victim_content_escaped(user_client, db, victims):
    v = victims["qilin"]
    v.name = "<img src=x onerror=alert(1)>"
    v.description = "<script>alert(2)</script>"
    db.commit()
    html = user_client.get("/empresas-vulneradas").text
    assert "<img src=x" not in html and "<script>alert(2)" not in html


def test_admin_panel_shows_ransomware_status(client, db, victims):
    make_user(db, "admin@example.com", role="admin")
    login(client, "admin@example.com")
    ingest.run_ransomware_ingest(force=True, client_factory=FakeClient)
    html = client.get("/admin/sources").text
    assert "ransomware.live" in html and "v2 pública" in html
