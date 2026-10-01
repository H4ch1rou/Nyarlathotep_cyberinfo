"""Orquestación de la ingesta: sincroniza fuentes, actualiza KEV y procesa cada fuente aislada
(si una falla, se registra en FetchLog/Source y se sigue con las demás)."""

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.ingest.http import HTML_ACCEPT, FetchError, HostPolicy, SafeFetcher
from app.ingest.items import RawItem
from app.ingest.kev import KevResult, update_kev
from app.ingest.normalize import normalize_url, safe_link, to_plain_text
from app.ingest.rss import FeedError, discover_feed_links, looks_like_feed, parse_feed
from app.ingest.scrape import first_paragraph, parse_listing
from app.ingest.sources import ScrapeConfig, sync_sources
from app.ingest.summarizer import Summarizer, SummaryInput, get_summarizer
from app.log import get_logger
from app.models import Article, FetchLog, Source, utcnow
from app.settings import get_settings

log = get_logger("ingest")

# Evita dos ingestas simultáneas dentro del mismo proceso worker (job horario + cola).
INGEST_LOCK = threading.Lock()
MAX_ARTICLE_FETCHES_PER_RUN = 10
MAX_ERROR_LEN = 1000


@dataclass
class SourceRunResult:
    source_id: str
    status: str  # ok | not_modified | error
    new_items: int = 0
    error: str | None = None


@dataclass
class IngestSummary:
    per_source: list[SourceRunResult] = field(default_factory=list)
    kev: KevResult | None = None


def build_fetcher(db: Session) -> SafeFetcher:
    sources = db.scalars(select(Source)).all()
    urls = [u for s in sources for u in (s.site_url, s.feed_url)]
    extra = list(get_settings().extra_allowed_hosts)
    # allowed_hosts por fuente se leen del YAML (no se guardan en BD).
    from app.ingest.sources import load_sources

    for cfg in load_sources():
        extra.extend(cfg.allowed_hosts)
    return SafeFetcher(HostPolicy.from_urls(urls, extra))


def run_ingest(only: Iterable[str] | None = None) -> IngestSummary:
    """Ingesta completa. Se usa desde el worker y desde la CLI (ingest-now)."""
    with INGEST_LOCK, SessionLocal() as db:
        sync_sources(db)
        summary = IngestSummary()
        with build_fetcher(db) as fetcher:
            summary.kev = update_kev(db, fetcher)
            if summary.kev.changed:
                on_kev_changed(db, summary.kev.changed)
            query = select(Source).where(Source.enabled.is_(True)).order_by(Source.id)
            if only:
                query = query.where(Source.id.in_(list(only)))
            summarizer = get_summarizer()
            for source in db.scalars(query).all():
                summary.per_source.append(ingest_source(db, fetcher, source, summarizer))
        ok = sum(1 for r in summary.per_source if r.status != "error")
        log.info(
            "ingest_finished",
            sources=len(summary.per_source),
            ok=ok,
            new_items=sum(r.new_items for r in summary.per_source),
        )
        return summary


def ingest_source(
    db: Session, fetcher: SafeFetcher, source: Source, summarizer: Summarizer
) -> SourceRunResult:
    source_id = source.id
    started = utcnow()
    fetch_log = FetchLog(source_id=source_id, started_at=started, status="running")
    db.add(fetch_log)
    db.commit()
    try:
        if source.method == "scrape":
            items, not_modified = _fetch_scrape(fetcher, source), False
        else:
            items, not_modified = _fetch_rss(fetcher, source)
        new_articles = [] if not_modified else _store_items(db, fetcher, source, items, summarizer)
        status = "not_modified" if not_modified else "ok"
        source.last_fetch_at = utcnow()
        source.last_success_at = source.last_fetch_at
        source.last_error = None
        source.consecutive_failures = 0
        source.items_last_fetch = len(new_articles)
        fetch_log.status = status
        fetch_log.new_items = len(new_articles)
        fetch_log.finished_at = utcnow()
        db.commit()
        if new_articles:
            on_new_articles(db, new_articles)
        log.info(
            "source_fetched",
            source=source_id,
            status=status,
            items=len(items),
            new_items=len(new_articles),
            duration_ms=int((utcnow() - started).total_seconds() * 1000),
        )
        return SourceRunResult(source_id, status, len(new_articles))
    except Exception as exc:
        db.rollback()
        error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LEN]
        source = db.get(Source, source_id)
        source.last_fetch_at = utcnow()
        source.last_error = error
        source.consecutive_failures = (source.consecutive_failures or 0) + 1
        source.items_last_fetch = 0
        fetch_log = db.get(FetchLog, fetch_log.id)
        fetch_log.status = "error"
        fetch_log.error = error
        fetch_log.finished_at = utcnow()
        db.commit()
        level = log.warning if isinstance(exc, FetchError | FeedError) else log.exception
        level("source_failed", source=source_id, error=error)
        return SourceRunResult(source_id, "error", 0, error)


def _fetch_rss(fetcher: SafeFetcher, source: Source) -> tuple[list[RawItem], bool]:
    res = fetcher.get(
        source.feed_url,
        etag=source.etag,
        last_modified=source.last_modified,
        max_bytes=source.max_bytes,
    )
    if res.not_modified:
        return [], True
    if not looks_like_feed(res.content):
        # El feed devolvió HTML: intentar con el <link rel="alternate"> declarado por la página.
        candidates = discover_feed_links(res.text, res.url)
        if not candidates:
            raise FeedError(
                "La URL devolvió HTML en lugar de RSS/Atom y no declara un feed alternativo "
                "(¿URL cambiada o desafío anti-bot?)"
            )
        log.warning("feed_alternate_used", source=source.id, url=candidates[0])
        res = fetcher.get(candidates[0])
    items = parse_feed(res.content, base_url=res.url, content_type=res.content_type)
    if not items:
        raise FeedError("Feed sin entradas")
    source.etag = res.headers.get("etag")
    source.last_modified = res.headers.get("last-modified")
    return items, False


def _fetch_scrape(fetcher: SafeFetcher, source: Source) -> list[RawItem]:
    if not fetcher.robots_allowed(source.feed_url):
        raise FetchError(f"robots.txt no permite rastrear {source.feed_url}")
    cfg = ScrapeConfig.model_validate(source.scrape_config or {})
    res = fetcher.get(source.feed_url, accept=HTML_ACCEPT)
    items = parse_listing(res.text, res.url, cfg)
    if not items:
        raise FeedError("El scraping no encontró elementos (¿cambió el HTML del sitio?)")
    return items


def _store_items(
    db: Session,
    fetcher: SafeFetcher,
    source: Source,
    items: list[RawItem],
    summarizer: Summarizer,
) -> list[Article]:
    now = utcnow()
    candidates: dict[str, tuple[str, RawItem]] = {}
    for item in items:
        url = safe_link(item.url)
        title = to_plain_text(item.title)[:500]
        if not url or not title:
            continue
        candidates.setdefault(normalize_url(url), (url, item))
    if not candidates:
        return []
    known = set(
        db.scalars(
            select(Article.url_normalized).where(Article.url_normalized.in_(list(candidates)))
        )
    )
    cfg = ScrapeConfig.model_validate(source.scrape_config or {})
    page_fetches = 0
    created: list[Article] = []
    for norm, (url, item) in candidates.items():
        if norm in known:
            continue
        page_text = None
        if (
            source.method == "scrape"
            and cfg.fetch_article_summary
            and not item.summary
            and page_fetches < MAX_ARTICLE_FETCHES_PER_RUN
        ):
            page_fetches += 1
            page_text = _article_first_paragraph(fetcher, url)
        title = to_plain_text(item.title)[:500]
        summary = summarizer.summarize(
            SummaryInput(
                title=title,
                url=url,
                language=source.language,
                feed_summary=item.summary,
                page_text=page_text,
            )
        )
        published = item.published_at or now
        if published > now + timedelta(hours=1):
            published = now
        article = Article(
            source_id=source.id,
            title=title,
            url=url,
            url_normalized=norm,
            summary=summary,
            published_at=published,
            ingested_at=now,
            language=source.language,
            type=source.type,
            region=source.region,
        )
        db.add(article)
        created.append(article)
    db.flush()
    return created


def _article_first_paragraph(fetcher: SafeFetcher, url: str) -> str | None:
    try:
        if not fetcher.robots_allowed(url):
            return None
        return first_paragraph(fetcher.get(url, accept=HTML_ACCEPT).text) or None
    except FetchError as exc:
        log.info("article_page_failed", url=url, error=str(exc))
        return None


# --- Puntos de extensión (clasificación y deduplicación, fase 3) -----------------------------
def on_new_articles(db: Session, articles: list[Article]) -> None:
    """Se invoca tras guardar artículos nuevos de una fuente."""


def on_kev_changed(db: Session, cve_ids: set[str]) -> None:
    """Se invoca cuando CVEs entran o salen del KEV."""


def reclassify_all(db: Session) -> int:
    return 0
