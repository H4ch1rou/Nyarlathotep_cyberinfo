"""Parser RSS/Atom seguro: defusedxml como barrera frente a XXE/billion laughs + feedparser."""

import calendar
import re
from datetime import UTC, datetime
from urllib.parse import urljoin
from xml.etree.ElementTree import ParseError

import feedparser
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring as defused_fromstring
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.ingest.items import RawItem

MAX_ITEMS_PER_FEED = 100
_ENTITY_DECL = re.compile(rb"<!ENTITY", re.I)


class FeedError(Exception):
    pass


def assert_safe_xml(content: bytes) -> None:
    """Rechaza documentos con entidades, DTD externos u otras construcciones peligrosas.

    Si el XML está mal formado (feedparser lo tolera en modo laxo) solo aceptamos que no
    declare entidades, para que ningún parser posterior pueda expandirlas.
    """
    try:
        defused_fromstring(content, forbid_dtd=False, forbid_entities=True, forbid_external=True)
    except DefusedXmlException as exc:
        raise FeedError(f"XML rechazado por seguridad: {type(exc).__name__}") from exc
    except ParseError:
        if _ENTITY_DECL.search(content):
            raise FeedError("XML mal formado con declaraciones de entidades") from None


def _entry_date(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        value = entry.get(key)
        if value:
            try:
                return datetime.fromtimestamp(calendar.timegm(value), tz=UTC)
            except (OverflowError, ValueError, TypeError):
                continue
    return None


def _entry_summary(entry) -> str | None:
    summary = entry.get("summary")
    if summary:
        return summary
    content = entry.get("content")
    if content:
        return content[0].get("value")
    return None


def parse_feed(content: bytes, base_url: str = "", content_type: str = "") -> list[RawItem]:
    assert_safe_xml(content)
    parsed = feedparser.parse(
        content,
        response_headers={"content-type": content_type or "application/xml"},
        sanitize_html=False,  # sanitizamos nosotros a texto plano con nh3
        resolve_relative_uris=False,
    )
    if not parsed.entries:
        if parsed.get("bozo"):
            raise FeedError(f"Feed inválido: {parsed.get('bozo_exception')}")
        return []
    items: list[RawItem] = []
    for entry in parsed.entries[:MAX_ITEMS_PER_FEED]:
        link = entry.get("link") or ""
        if not link:
            for alt in entry.get("links", []):
                if alt.get("rel") == "alternate" and alt.get("href"):
                    link = alt["href"]
                    break
        if link and base_url:
            link = urljoin(base_url, link)
        items.append(
            RawItem(
                title=entry.get("title") or "",
                url=link,
                summary=_entry_summary(entry),
                published_at=_entry_date(entry),
            )
        )
    return items


def looks_like_feed(content: bytes) -> bool:
    head = content[:2048].lstrip().lower()
    return head.startswith(b"<?xml") or b"<rss" in head or b"<feed" in head


def discover_feed_links(html: str, base_url: str) -> list[str]:
    """Busca <link rel="alternate" type="application/rss+xml|atom+xml"> en una página HTML."""
    tree = HTMLParser(html)
    found = []
    for node in tree.css("link[rel]"):
        rel = (node.attributes.get("rel") or "").lower()
        typ = (node.attributes.get("type") or "").lower()
        href = node.attributes.get("href")
        if "alternate" in rel and typ in ("application/rss+xml", "application/atom+xml") and href:
            found.append(urljoin(base_url, href))
    return found
