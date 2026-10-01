"""Orquestación de la ingesta: sincroniza fuentes, actualiza KEV y procesa cada fuente aislada
(si una falla, se registra en FetchLog/Source y se sigue con las demás)."""

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.classify.classifier import apply_classification, build_classifier
from app.classify.rules import get_rules
from app.db import SessionLocal
from app.dedup.cluster import assign_cluster
from app.ingest.http import HTML_ACCEPT, FetchError, HostPolicy, SafeFetcher
from app.ingest.items import RawItem
from app.ingest.kev import KevResult, update_kev
from app.ingest.normalize import normalize_url, safe_link, to_plain_text
from app.ingest.rss import FeedError, discover_feed_links, looks_like_feed, parse_feed
from app.ingest.scrape import first_paragraph, parse_listing
from app.ingest.sources import ScrapeConfig, SourceConfig, load_sources, sync_sources
from app.ingest.summarizer import Summarizer, SummaryInput, get_summarizer
from app.log import get_logger
from app.models import (
    AppState,
    Article,
    FetchLog,
    Source,
    StoryCluster,
    article_cve,
    utcnow,
)
from app.notify import on_critical_article
from app.settings import get_settings

log = get_logger("ingest")

# Evita dos ingestas simultáneas dentro del mismo proceso worker (job horario + cola).
INGEST_LOCK = threading.Lock()
MAX_ARTICLE_FETCHES_PER_RUN = 10
MAX_ERROR_LEN = 1000
DUE_TOLERANCE = timedelta(seconds=60)
KEV_CHECKED_KEY = "kev_checked_at"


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


def build_fetcher(db: Session, configs: list[SourceConfig] | None = None) -> SafeFetcher:
    sources = db.scalars(select(Source)).all()
    urls = [u for s in sources for u in (s.site_url, s.feed_url)]
    extra = list(get_settings().extra_allowed_hosts)
    # allowed_hosts por fuente se leen del YAML (no se guardan en BD).
    for cfg in configs if configs is not None else load_sources():
        extra.extend(cfg.allowed_hosts)
    return SafeFetcher(HostPolicy.from_urls(urls, extra))


def refresh_interval(source: Source) -> timedelta:
    return timedelta(minutes=source.refresh_minutes or get_settings().ingest_interval_minutes)


def next_fetch_at(source: Source) -> datetime | None:
    if source.last_fetch_at is None:
        return None
    return source.last_fetch_at + refresh_interval(source)


def is_due(source: Source, now: datetime | None = None) -> bool:
    """Toca consultar la fuente si nunca se consultó o ya pasó su intervalo. La tolerancia
    evita saltarse una vuelta del scheduler por unos segundos de diferencia."""
    nxt = next_fetch_at(source)
    return nxt is None or (now or utcnow()) >= nxt - DUE_TOLERANCE


def _kev_due(db: Session, now: datetime) -> bool:
    row = db.get(AppState, KEV_CHECKED_KEY)
    if row is None or not row.value:
        return True
    last = datetime.fromisoformat(row.value)
    return now - last >= timedelta(minutes=get_settings().kev_refresh_minutes) - DUE_TOLERANCE


def _mark_kev_checked(db: Session, now: datetime) -> None:
    row = db.get(AppState, KEV_CHECKED_KEY)
    if row is None:
        db.add(AppState(key=KEV_CHECKED_KEY, value=now.isoformat()))
    else:
        row.value = now.isoformat()
    db.commit()


def run_ingest(only: Iterable[str] | None = None, *, due_only: bool = False) -> IngestSummary:
    """Ingesta. Con `due_only` (job periódico del worker) solo procesa las fuentes cuyo
    `refresh_minutes` ya venció y el KEV si toca; sin él (CLI, "Actualizar ahora") procesa
    todas las fuentes habilitadas."""
    with INGEST_LOCK, SessionLocal() as db:
        configs = load_sources()
        sync_sources(db, configs)
        summary = IngestSummary()
        now = utcnow()
        query = select(Source).where(Source.enabled.is_(True)).order_by(Source.id)
        if only:
            query = query.where(Source.id.in_(list(only)))
        sources = db.scalars(query).all()
        if due_only:
            sources = [s for s in sources if is_due(s, now)]
        kev_due = not due_only or _kev_due(db, now)
        if not sources and not kev_due:
            log.debug("ingest_nothing_due")
            return summary
        with build_fetcher(db, configs) as fetcher:
            if kev_due:
                summary.kev = update_kev(db, fetcher)
                _mark_kev_checked(db, now)
                if summary.kev.changed:
                    on_kev_changed(db, summary.kev.changed)
            summarizer = get_summarizer()
            for source in sources:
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
        if new_articles:
            # En la misma transacción: los artículos se guardan ya clasificados y agrupados.
            on_new_articles(db, new_articles)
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
        for article in new_articles:
            if article.criticality == "critical":
                on_critical_article(article)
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
    """Clasifica y agrupa los artículos nuevos de una fuente (sin commit)."""
    clf = build_classifier(db)
    for article in articles:
        apply_classification(db, article, clf)
    db.flush()
    for article in articles:
        assign_cluster(db, article, clf.rules.dedup)


def on_kev_changed(db: Session, cve_ids: set[str]) -> int:
    """Reclasifica los artículos cuyos CVEs entraron o salieron del KEV."""
    articles = db.scalars(
        select(Article)
        .join(article_cve, article_cve.c.article_id == Article.id)
        .where(article_cve.c.cve_id.in_(list(cve_ids)))
        .distinct()
    ).all()
    if not articles:
        return 0
    clf = build_classifier(db)
    for article in articles:
        apply_classification(db, article, clf)
    db.commit()
    log.info("kev_reclassified", articles=len(articles))
    return len(articles)


def reclassify_all(db: Session, batch_size: int = 500) -> int:
    """Reclasifica todo (tras cambiar rules.yaml). No rehace los clusters existentes."""
    get_rules.cache_clear()
    clf = build_classifier(db)
    total = 0
    last_id = 0
    while True:
        batch = db.scalars(
            select(Article).where(Article.id > last_id).order_by(Article.id).limit(batch_size)
        ).all()
        if not batch:
            break
        for article in batch:
            apply_classification(db, article, clf)
        db.commit()
        total += len(batch)
        last_id = batch[-1].id
    log.info("reclassified_all", articles=total)
    return total


def recluster_all(db: Session) -> int:
    """Rehace todos los clusters en orden cronológico (tras cambiar las reglas de dedup)."""
    rules = get_rules().dedup
    db.execute(update(Article).values(cluster_id=None, is_cluster_primary=True))
    db.execute(delete(StoryCluster))
    db.commit()
    clustered = 0
    for article in db.scalars(select(Article).order_by(Article.published_at, Article.id)).all():
        if assign_cluster(db, article, rules) is not None:
            clustered += 1
    db.commit()
    log.info("reclustered_all", clustered=clustered)
    return clustered
