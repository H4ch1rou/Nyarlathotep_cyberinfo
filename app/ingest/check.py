"""Verificación en vivo de las fuentes configuradas (python -m app.cli check-feeds).

No escribe en la BD: solo informa si cada feed responde, cuántas entradas trae y, si la URL
no es un feed, qué <link rel="alternate"> declara la página.
"""

from app.ingest.http import HTML_ACCEPT, FetchError, HostPolicy, SafeFetcher
from app.ingest.rss import FeedError, discover_feed_links, looks_like_feed, parse_feed
from app.ingest.scrape import parse_listing
from app.ingest.sources import load_sources
from app.settings import get_settings


def check_all() -> int:
    configs = load_sources()
    urls = [str(u) for c in configs for u in (c.site_url, c.feed_url)]
    extra = list(get_settings().extra_allowed_hosts) + [h for c in configs for h in c.allowed_hosts]
    failures = 0
    with SafeFetcher(HostPolicy.from_urls(urls, extra)) as fetcher:
        for cfg in configs:
            label = f"{cfg.id:24} {cfg.method:6}"
            try:
                if cfg.method == "scrape":
                    res = fetcher.get(str(cfg.feed_url), accept=HTML_ACCEPT)
                    items = parse_listing(res.text, res.url, cfg.scrape)
                    newest = max((i.published_at for i in items if i.published_at), default=None)
                else:
                    res = fetcher.get(str(cfg.feed_url), max_bytes=cfg.max_bytes)
                    if not looks_like_feed(res.content):
                        alts = discover_feed_links(res.text, res.url)
                        raise FeedError(f"no es un feed; alternativos declarados: {alts or '-'}")
                    items = parse_feed(res.content, res.url, res.content_type)
                    newest = max((i.published_at for i in items if i.published_at), default=None)
                status = "OK " if items else "VACÍO"
                failures += 0 if items else 1
                print(
                    f"{status} {label} n={len(items):<3} último={newest:%Y-%m-%d}"
                    if newest
                    else f"{status} {label} n={len(items):<3}"
                )
            except (FetchError, FeedError) as exc:
                failures += 1
                print(f"ERR {label} {exc}")
    print(f"\n{len(configs) - failures}/{len(configs)} fuentes OK")
    return failures
