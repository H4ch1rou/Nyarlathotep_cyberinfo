"""Scraping de respaldo con selectolax, guiado por los selectores CSS de sources.yaml."""

from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

from app.ingest.dates import parse_date
from app.ingest.items import RawItem
from app.ingest.sources import ScrapeConfig

MAX_ITEMS_PER_PAGE = 50
MIN_PARAGRAPH_CHARS = 40


def _text(node: Node) -> str:
    return " ".join(node.text(separator=" ").split())


def _first(node: Node, selector: str) -> Node | None:
    return node.css_first(selector) if selector else None


def parse_listing(html: str, base_url: str, cfg: ScrapeConfig) -> list[RawItem]:
    tree = HTMLParser(html)
    items: list[RawItem] = []
    for node in tree.css(cfg.list_selector)[:MAX_ITEMS_PER_PAGE]:
        title_node = _first(node, cfg.title_selector) or node
        link_node = _first(node, cfg.link_selector) or node.css_first("a[href]")
        href = link_node.attributes.get("href") if link_node else None
        if not href:
            continue
        summary_node = _first(node, cfg.summary_selector)
        date_node = _first(node, cfg.date_selector)
        published = None
        if date_node is not None:
            published = parse_date(
                date_node.attributes.get("datetime") or _text(date_node),
                cfg.timezone,
            )
        items.append(
            RawItem(
                title=_text(title_node),
                url=urljoin(base_url, href),
                summary=_text(summary_node) if summary_node else None,
                published_at=published,
            )
        )
    return items


def first_paragraph(html: str) -> str:
    """Primer párrafo con contenido real del artículo (para fuentes scrape sin resumen)."""
    tree = HTMLParser(html)
    for scope in ("article", "main", "body"):
        root = tree.css_first(scope)
        if root is None:
            continue
        for p in root.css("p"):
            text = _text(p)
            if len(text) >= MIN_PARAGRAPH_CHARS:
                return text
    return ""
