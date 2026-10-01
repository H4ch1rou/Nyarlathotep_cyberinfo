import pytest

from app.ingest.items import RawItem
from app.ingest.kev import apply_kev, parse_kev
from app.ingest.rss import FeedError, discover_feed_links, looks_like_feed, parse_feed
from app.ingest.scrape import first_paragraph, parse_listing
from app.ingest.sources import ScrapeConfig, SourceConfig, load_sources
from app.models import CVE
from tests.conftest import FIXTURES

CSIRT_CFG = ScrapeConfig(
    list_selector="div.rounded-lg.shadow-md",
    title_selector="h2",
    link_selector="a.mb-1",
    date_selector="time",
    timezone="America/Santiago",
)


def read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_rss2_parsing():
    items = parse_feed(read("rss/rss2_basic.xml"), "https://news.example.com/")
    assert len(items) == 3
    first = items[0]
    assert first.title.startswith("Critical RCE in ExampleVPN")
    assert first.url.startswith("https://news.example.com/2026/rce-examplevpn/")
    assert first.published_at.isoformat() == "2026-09-30T14:00:00+00:00"
    assert "actively exploiting" in first.summary
    # content:encoded como respaldo cuando no hay description
    assert "content:encoded" in items[1].summary


def test_atom_parsing_resolves_relative_links():
    items = parse_feed(read("rss/atom_basic.xml"), "https://research.example.org/feed.atom")
    assert len(items) == 1
    assert items[0].url == "https://research.example.org/posts/apt-loader/"
    assert items[0].published_at is not None


@pytest.mark.parametrize("name", ["rss/billion_laughs.xml", "rss/xxe.xml"])
def test_dangerous_xml_is_rejected(name):
    with pytest.raises(FeedError):
        parse_feed(read(name))


def test_malformed_xml_with_entities_rejected():
    payload = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss><channel><item>'
    with pytest.raises(FeedError):
        parse_feed(payload)


def test_html_is_not_a_feed_and_alternate_is_discovered():
    html = read("html/page_with_alternate.html")
    assert not looks_like_feed(html)
    links = discover_feed_links(html.decode(), "https://blog.example.com/")
    assert links == ["https://blog.example.com/feed.xml"]


def test_scrape_listing_csirt():
    items = parse_listing(
        read("html/csirt_listing.html").decode(), "https://csirt.gob.cl/alertas/", CSIRT_CFG
    )
    assert [i.title for i in items] == [
        "WordPress - Vulnerabilidad Crítica",
        "Movistar - Campaña Fraudulenta",
    ]
    assert items[0].url == "https://csirt.gob.cl/alertas/avc26-00738/"
    assert items[0].published_at.isoformat() == "2026-09-28T19:25:00+00:00"
    assert items[0].summary is None


def test_first_paragraph_skips_short_and_nav():
    text = first_paragraph(read("html/csirt_article.html").decode())
    assert text.startswith("El CSIRT de Gobierno informa")


def test_kev_parse_and_apply(db):
    catalog = parse_kev(read("kev_sample.json"))
    assert set(catalog) == {"CVE-2026-1234", "CVE-2021-44228"}
    db.add(CVE(id="CVE-2020-0001", in_kev=True))
    db.add(CVE(id="CVE-2026-1234", in_kev=False))
    db.commit()
    changed = apply_kev(db, catalog)
    # Entra CVE-2026-1234, se crea CVE-2021-44228, sale CVE-2020-0001.
    assert changed == {"CVE-2026-1234", "CVE-2021-44228", "CVE-2020-0001"}
    assert db.get(CVE, "CVE-2026-1234").in_kev
    assert not db.get(CVE, "CVE-2020-0001").in_kev
    assert apply_kev(db, catalog) == set()


def test_kev_rejects_empty():
    with pytest.raises(ValueError):
        parse_kev(b'{"vulnerabilities": []}')


def test_sources_yaml_is_valid():
    sources = load_sources()
    assert len(sources) >= 25
    assert {s.type for s in sources} == {"news", "research", "official_alert", "community"}
    scrape = [s for s in sources if s.method == "scrape"]
    assert all(s.scrape and s.scrape.list_selector for s in scrape)


def test_source_config_scrape_requires_selectors():
    with pytest.raises(ValueError):
        SourceConfig(
            id="x1",
            name="X",
            site_url="https://x.example",
            feed_url="https://x.example/list",
            method="scrape",
            language="es",
            type="news",
        )


def test_raw_item_defaults():
    item = RawItem(title="t", url="u")
    assert item.summary is None and item.published_at is None
