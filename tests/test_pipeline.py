"""Ingesta extremo a extremo con transporte simulado (sin red)."""

import httpx
from sqlalchemy import select, text

from app.ingest.http import HostPolicy, SafeFetcher
from app.ingest.pipeline import ingest_source
from app.ingest.sources import SourceConfig, sync_sources
from app.ingest.summarizer import FeedExcerptSummarizer
from app.models import Article, FetchLog, Source
from tests.conftest import FIXTURES

FEEDS = {
    "news.example.com": (FIXTURES / "rss/rss2_basic.xml").read_bytes(),
    "csirt.example.cl": (FIXTURES / "html/csirt_listing.html").read_bytes(),
}


def handler(request: httpx.Request) -> httpx.Response:
    host = request.url.host
    if request.url.path == "/robots.txt":
        return httpx.Response(404)
    if host == "broken.example.com":
        return httpx.Response(500)
    if host == "csirt.example.cl" and request.url.path.startswith("/alertas/a"):
        return httpx.Response(200, content=(FIXTURES / "html/csirt_article.html").read_bytes())
    if host in FEEDS:
        return httpx.Response(200, content=FEEDS[host], headers={"ETag": '"v1"'})
    return httpx.Response(404)


def configs():
    return [
        SourceConfig(
            id="news",
            name="News",
            site_url="https://news.example.com",
            feed_url="https://news.example.com/feed",
            language="en",
            type="news",
        ),
        SourceConfig(
            id="broken",
            name="Broken",
            site_url="https://broken.example.com",
            feed_url="https://broken.example.com/feed",
            language="en",
            type="news",
        ),
        SourceConfig(
            id="csirt",
            name="CSIRT",
            site_url="https://csirt.example.cl",
            feed_url="https://csirt.example.cl/alertas/",
            method="scrape",
            language="es",
            type="official_alert",
            region="chile",
            scrape={
                "list_selector": "div.rounded-lg.shadow-md",
                "title_selector": "h2",
                "link_selector": "a.mb-1",
                "date_selector": "time",
                "timezone": "America/Santiago",
            },
        ),
    ]


def fetcher():
    return SafeFetcher(
        HostPolicy.from_urls(
            ["https://news.example.com", "https://broken.example.com", "https://csirt.example.cl"]
        ),
        transport=httpx.MockTransport(handler),
        resolver=lambda host, port: "93.184.216.34",
    )


def run(db, source_id):
    with fetcher() as f:
        return ingest_source(db, f, db.get(Source, source_id), FeedExcerptSummarizer(300))


def test_rss_ingest_sanitizes_and_dedups(db):
    sync_sources(db, configs())
    result = run(db, "news")
    assert result.status == "ok"
    # El ítem con link javascript: se descarta.
    assert result.new_items == 2
    arts = db.scalars(select(Article).order_by(Article.published_at.desc())).all()
    assert arts[0].url_normalized == "https://news.example.com/2026/rce-examplevpn"
    assert "<" not in arts[0].summary and "alert" not in arts[0].summary
    assert "<" not in arts[1].title
    assert arts[1].title == "Title with markup"
    src = db.get(Source, "news")
    assert src.etag == '"v1"' and src.consecutive_failures == 0 and src.items_last_fetch == 2
    # Segunda corrida: nada nuevo.
    assert run(db, "news").new_items == 0
    assert db.query(Article).count() == 2


def test_failing_source_is_isolated_and_logged(db):
    sync_sources(db, configs())
    result = run(db, "broken")
    assert result.status == "error"
    assert "HTTP 500" in result.error
    src = db.get(Source, "broken")
    assert src.consecutive_failures == 1 and "HTTP 500" in src.last_error
    log = db.scalars(select(FetchLog).where(FetchLog.source_id == "broken")).one()
    assert log.status == "error" and log.finished_at is not None
    # Las demás fuentes siguen funcionando.
    assert run(db, "news").status == "ok"
    run(db, "broken")
    db.refresh(src)
    assert src.consecutive_failures == 2


def test_scrape_ingest_uses_article_first_paragraph(db):
    sync_sources(db, configs())
    result = run(db, "csirt")
    assert result.status == "ok" and result.new_items == 2
    art = db.scalars(select(Article).where(Article.title.like("WordPress%"))).one()
    assert art.summary.startswith("El CSIRT de Gobierno informa")
    assert art.region == "chile" and art.type == "official_alert" and art.language == "es"


def test_fts_index_populated(db):
    sync_sources(db, configs())
    run(db, "news")
    rows = db.execute(text("SELECT rowid FROM article_fts WHERE article_fts MATCH 'examplevpn'"))
    assert len(rows.all()) == 1


def test_sync_disables_removed_sources(db):
    sync_sources(db, configs())
    result = sync_sources(db, configs()[:1])
    assert result["disabled"] == 2
    assert not db.get(Source, "broken").enabled
