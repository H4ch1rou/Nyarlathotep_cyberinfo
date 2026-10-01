import pytest

from app.ingest.dates import parse_date
from app.ingest.normalize import normalize_url, safe_link, to_plain_text, truncate_words
from app.ingest.summarizer import FeedExcerptSummarizer, SummaryInput


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://Example.com/a/b/?utm_source=x&utm_medium=y&id=3#frag",
            "https://example.com/a/b?id=3",
        ),
        ("http://example.com/path/", "https://example.com/path"),
        ("https://example.com/", "https://example.com"),
        ("https://example.com:443/x?b=2&a=1", "https://example.com/x?a=1&b=2"),
        ("https://example.com/x?fbclid=abc&gclid=1", "https://example.com/x"),
        ("https://example.com:8443/x", "https://example.com:8443/x"),
    ],
)
def test_normalize_url(raw, expected):
    assert normalize_url(raw) == expected


def test_normalize_same_story_variants_collide():
    a = normalize_url("https://news.example.com/story/?utm_campaign=rss")
    b = normalize_url("http://NEWS.example.com/story#comments")
    assert a == b


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox",
        "file:///etc/passwd",
        "//no-scheme.example.com",
        "https://",
        'https://example.com/"onmouseover="x',
        "",
        None,
    ],
)
def test_safe_link_rejects(url):
    assert safe_link(url) is None


def test_safe_link_accepts_http_https():
    assert safe_link(" https://example.com/a ") == "https://example.com/a"
    assert safe_link("http://example.com") == "http://example.com"


def test_plain_text_strips_markup_and_scripts():
    raw = "<p>Hola <b>mundo</b></p><script>alert('x')</script><style>p{}</style>&amp; más"
    assert to_plain_text(raw) == "Hola mundo & más"


def test_plain_text_double_escaped_markup():
    assert to_plain_text("&lt;p&gt;Texto &lt;em&gt;escapado&lt;/em&gt;&lt;/p&gt;") == (
        "Texto escapado"
    )


def test_plain_text_xss_payloads():
    payloads = [
        "<img src=x onerror=alert(1)>",
        "<svg/onload=alert(1)>",
        "<a href='javascript:alert(1)'>click</a>",
        "<iframe src=//evil></iframe>",
        "&lt;script&gt;alert(1)&lt;/script&gt;",
    ]
    for p in payloads:
        out = to_plain_text(p)
        assert "<" not in out.replace("< ", "")
        assert "onerror" not in out and "onload" not in out


def test_truncate_on_word_boundary():
    text = "palabra " * 100
    out = truncate_words(text.strip(), 300)
    assert len(out) <= 301
    assert out.endswith("…")
    assert not out[:-1].endswith(" ")
    assert out[:-1].split(" ")[-1] == "palabra"


def test_truncate_short_text_untouched():
    assert truncate_words("corto", 300) == "corto"


def test_summarizer_uses_feed_then_page_text():
    s = FeedExcerptSummarizer(50)
    item = SummaryInput("Título", "https://x", "es", "<p>Resumen del feed</p>")
    assert s.summarize(item) == "Resumen del feed"
    item = SummaryInput("Título", "https://x", "es", "", page_text="Primer párrafo de la página")
    assert s.summarize(item) == "Primer párrafo de la página"
    item = SummaryInput("Mismo", "https://x", "es", "Mismo")
    assert s.summarize(item) == ""


@pytest.mark.parametrize(
    ("raw", "iso"),
    [
        ("2026-09-28T10:00:00Z", "2026-09-28T10:00:00+00:00"),
        ("Wed, 30 Sep 2026 14:00:00 +0000", "2026-09-30T14:00:00+00:00"),
        ("28 de septiembre de 2026 a las 16:25", "2026-09-28T19:25:00+00:00"),
        ("3 de marzo de 2026", "2026-03-03T03:00:00+00:00"),
        ("28/09/2026 16:25", "2026-09-28T19:25:00+00:00"),
    ],
)
def test_parse_date_santiago(raw, iso):
    assert parse_date(raw, "America/Santiago").isoformat() == iso


def test_parse_date_invalid():
    assert parse_date("no es una fecha") is None
    assert parse_date("") is None
