"""Frecuencia de actualización por fuente (refresh_minutes) y job periódico del worker."""

from datetime import timedelta

import pytest

from app.ingest import pipeline
from app.ingest.kev import KevResult
from app.ingest.pipeline import SourceRunResult, is_due, next_fetch_at, run_ingest
from app.ingest.sources import SourceConfig, load_sources, sync_sources
from app.models import Source, utcnow


def cfg(sid, refresh=None):
    return SourceConfig(
        id=sid,
        name=sid,
        site_url=f"https://{sid}.example.com",
        feed_url=f"https://{sid}.example.com/feed",
        language="en",
        type="news",
        refresh_minutes=refresh,
    )


CONFIGS = [cfg("fast", 15), cfg("default"), cfg("slow", 360)]


@pytest.fixture
def fake_run(monkeypatch):
    """Sustituye red y KEV: registra qué fuentes se procesaron."""
    calls = {"sources": [], "kev": 0}

    def fake_ingest_source(db, fetcher, source, summarizer):
        source.last_fetch_at = utcnow()
        db.commit()
        calls["sources"].append(source.id)
        return SourceRunResult(source.id, "ok")

    def fake_kev(db, fetcher):
        calls["kev"] += 1
        return KevResult("not_modified")

    monkeypatch.setattr(pipeline, "load_sources", lambda *a, **k: CONFIGS)
    monkeypatch.setattr(pipeline, "ingest_source", fake_ingest_source)
    monkeypatch.setattr(pipeline, "update_kev", fake_kev)
    monkeypatch.setattr(pipeline, "build_fetcher", lambda db, configs=None: _NullFetcher())
    return calls


class _NullFetcher:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def set_last_fetch(db, **minutes_ago):
    for sid, mins in minutes_ago.items():
        db.get(Source, sid).last_fetch_at = utcnow() - timedelta(minutes=mins)
    db.commit()


def test_is_due_and_next_fetch():
    now = utcnow()
    s = Source(id="x", refresh_minutes=30, last_fetch_at=None)
    assert is_due(s, now) and next_fetch_at(s) is None
    s.last_fetch_at = now - timedelta(minutes=10)
    assert not is_due(s, now)
    assert next_fetch_at(s) == s.last_fetch_at + timedelta(minutes=30)
    s.last_fetch_at = now - timedelta(minutes=29, seconds=30)  # dentro de la tolerancia
    assert is_due(s, now)
    s.refresh_minutes = None  # usa INGEST_INTERVAL_MINUTES (60)
    s.last_fetch_at = now - timedelta(minutes=45)
    assert not is_due(s, now)


def test_first_run_processes_everything(db, fake_run):
    sync_sources(db, CONFIGS)
    run_ingest(due_only=True)
    assert sorted(fake_run["sources"]) == ["default", "fast", "slow"]
    assert fake_run["kev"] == 1


def test_only_due_sources_are_fetched(db, fake_run):
    sync_sources(db, CONFIGS)
    set_last_fetch(db, fast=20, default=20, slow=20)
    run_ingest(due_only=True)
    assert fake_run["sources"] == ["fast"]
    set_last_fetch(db, fast=0, default=61, slow=200)
    run_ingest(due_only=True)
    assert fake_run["sources"] == ["fast", "default"]


def test_nothing_due_skips_network(db, fake_run, monkeypatch):
    sync_sources(db, CONFIGS)
    run_ingest(due_only=True)  # primera vuelta: todo + KEV
    fake_run["sources"].clear()
    monkeypatch.setattr(
        pipeline,
        "build_fetcher",
        lambda db, configs=None: pytest.fail("no debería abrir el fetcher"),
    )
    summary = run_ingest(due_only=True)
    assert summary.per_source == [] and fake_run["sources"] == []
    assert fake_run["kev"] == 1  # KEV tampoco tocaba todavía


def test_manual_run_forces_all_sources_and_kev(db, fake_run):
    sync_sources(db, CONFIGS)
    set_last_fetch(db, fast=1, default=1, slow=1)
    run_ingest()  # "Actualizar ahora" / CLI
    assert sorted(fake_run["sources"]) == ["default", "fast", "slow"]
    assert fake_run["kev"] == 1


def test_disabled_sources_never_fetched(db, fake_run, monkeypatch):
    # El YAML es la fuente de verdad: se deshabilita ahí, no en la BD.
    disabled = cfg("slow", 360).model_copy(update={"enabled": False})
    monkeypatch.setattr(pipeline, "load_sources", lambda *a, **k: [*CONFIGS[:2], disabled])
    run_ingest(due_only=True)
    run_ingest()
    assert "slow" not in fake_run["sources"]


def test_refresh_minutes_validation():
    with pytest.raises(ValueError):
        cfg("bad", 1)
    with pytest.raises(ValueError):
        cfg("bad", 2000)


def test_sources_yaml_frequencies():
    by_id = {s.id: s for s in load_sources()}
    assert all(s.refresh_minutes for s in by_id.values())
    for s in by_id.values():
        if s.type == "official_alert":
            assert s.refresh_minutes <= 15
    assert by_id["project-zero"].refresh_minutes >= 180


def test_worker_periodic_job_uses_due_only(monkeypatch):
    from app import worker

    seen = {}
    monkeypatch.setattr(worker, "run_ingest", lambda **kw: seen.update(kw))
    worker.job_ingest()
    assert seen == {"due_only": True}
    sched = worker.build_scheduler()
    job = sched.get_job("ingest")
    assert job.trigger.interval == timedelta(minutes=5)


def test_admin_panel_shows_frequency(client, db):
    from tests.conftest import login, make_user

    sync_sources(db, CONFIGS)
    set_last_fetch(db, fast=5)
    make_user(db, "admin@example.com", role="admin")
    login(client, "admin@example.com")
    html = client.get("/admin/sources").text
    assert "cada 15 min" in html and "cada 6 h" in html and "cada 1 h" in html
    assert "en 10 min" in html or "en 9 min" in html
