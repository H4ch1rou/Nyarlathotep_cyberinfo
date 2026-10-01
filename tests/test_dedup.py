from datetime import timedelta

import pytest

from app.classify.classifier import apply_classification, build_classifier
from app.classify.rules import DedupRules
from app.dedup.cluster import assign_cluster, normalize_title, title_similarity
from app.ingest.normalize import normalize_url
from app.ingest.pipeline import on_kev_changed, on_new_articles
from app.ingest.sources import SourceConfig, sync_sources
from app.models import CVE, Article, StoryCluster, utcnow

RULES = DedupRules(window_hours=72, title_similarity=85, min_title_tokens=4)
NOW = utcnow()


@pytest.fixture
def sources(db):
    def cfg(sid, typ="news"):
        return SourceConfig(
            id=sid,
            name=sid.upper(),
            site_url=f"https://{sid}.example.com",
            feed_url=f"https://{sid}.example.com/feed",
            language="en",
            type=typ,
        )

    sync_sources(db, [cfg("alpha"), cfg("beta"), cfg("gamma"), cfg("cisa", "official_alert")])


def add(db, source, title, hours_ago=0, summary=""):
    url = f"https://{source}.example.com/{abs(hash((title, hours_ago)))}"
    art = Article(
        source_id=source,
        title=title,
        url=url,
        url_normalized=normalize_url(url),
        summary=summary,
        published_at=NOW - timedelta(hours=hours_ago),
        language="en",
        type="news",
    )
    db.add(art)
    db.flush()
    clf = build_classifier(db)
    apply_classification(db, art, clf)
    db.flush()
    return art


def test_normalize_title():
    assert normalize_title("The New Chrome Zero-Day: Patch Now!") == "chrome zero day patch now"
    assert normalize_title("Explotación de la vulnerabilidad") == "explotacion vulnerabilidad"


def test_similarity_threshold_examples():
    a = normalize_title("Microsoft fixes actively exploited Windows zero-day")
    b = normalize_title("Microsoft fixes Windows zero-day actively exploited in attacks")
    c = normalize_title("Ransomware gang leaks data stolen from hospital")
    assert title_similarity(a, b) >= 85
    assert title_similarity(a, c) < 85


def test_cluster_by_similar_title(db, sources):
    a = add(db, "alpha", "Microsoft fixes actively exploited Windows zero-day", 10)
    assign_cluster(db, a, RULES)
    b = add(db, "beta", "Microsoft fixes Windows zero-day actively exploited in attacks", 5)
    cluster = assign_cluster(db, b, RULES)
    assert cluster is not None and a.cluster_id == b.cluster_id == cluster.id
    # Principal: el más antiguo.
    assert a.is_cluster_primary and not b.is_cluster_primary


def test_cluster_by_shared_cve(db, sources):
    a = add(db, "alpha", "Fortinet warns customers", 20, "Fix for CVE-2026-11111")
    b = add(db, "beta", "Totally different headline here today", 2, "about CVE-2026-11111")
    assign_cluster(db, a, RULES)
    assert assign_cluster(db, b, RULES) is not None
    assert a.cluster_id == b.cluster_id


def test_official_source_is_primary(db, sources):
    a = add(db, "alpha", "Ivanti Connect Secure flaw exploited", 30, "CVE-2026-22222")
    b = add(db, "cisa", "CISA adds Ivanti flaw to catalog", 1, "CVE-2026-22222")
    assign_cluster(db, a, RULES)
    assign_cluster(db, b, RULES)
    assert b.is_cluster_primary and not a.is_cluster_primary


def test_outside_window_not_clustered(db, sources):
    a = add(db, "alpha", "Microsoft fixes actively exploited Windows zero-day", 100)
    b = add(db, "beta", "Microsoft fixes actively exploited Windows zero-day", 0)
    assign_cluster(db, a, RULES)
    assert assign_cluster(db, b, RULES) is None
    assert a.cluster_id is None and b.cluster_id is None


def test_same_source_not_clustered(db, sources):
    a = add(db, "alpha", "Microsoft fixes actively exploited Windows zero-day", 3)
    b = add(db, "alpha", "Microsoft fixes actively exploited Windows zero-day again", 1)
    assign_cluster(db, a, RULES)
    assert assign_cluster(db, b, RULES) is None


def test_short_titles_only_cluster_by_cve(db, sources):
    a = add(db, "alpha", "Patch Tuesday", 3)
    b = add(db, "beta", "Patch Tuesday roundup", 1)
    assign_cluster(db, a, RULES)
    assert assign_cluster(db, b, RULES) is None


def test_different_stories_not_clustered(db, sources):
    a = add(db, "alpha", "Ransomware gang leaks data stolen from hospital", 3)
    b = add(db, "beta", "Google patches Chrome zero-day exploited in attacks", 1)
    assign_cluster(db, a, RULES)
    assert assign_cluster(db, b, RULES) is None


def test_third_article_joins_existing_cluster(db, sources):
    a = add(db, "alpha", "Cisco warns of critical ASA firewall flaw", 10, "CVE-2026-33333")
    b = add(db, "beta", "Cisco ASA flaw", 5, "CVE-2026-33333")
    c = add(db, "gamma", "Cisco warns of critical ASA firewall flaw exploited", 1)
    for art in (a, b, c):
        assign_cluster(db, art, RULES)
    assert a.cluster_id == b.cluster_id == c.cluster_id
    assert db.query(StoryCluster).count() == 1


def test_pipeline_hook_classifies_and_clusters(db, sources):
    a = add(db, "alpha", "Microsoft fixes actively exploited Windows zero-day", 10)
    on_new_articles(db, [a])
    b = Article(
        source_id="beta",
        title="Microsoft fixes Windows zero-day actively exploited in attacks",
        url="https://beta.example.com/x",
        url_normalized="https://beta.example.com/x",
        summary="",
        published_at=NOW,
        language="en",
        type="news",
    )
    db.add(b)
    db.flush()
    on_new_articles(db, [b])
    assert b.criticality == "critical"
    assert b.cluster_id == a.cluster_id is not None


def test_batch_with_shared_new_cve(db, sources):
    arts = []
    for i, src in enumerate(("alpha", "beta")):
        art = Article(
            source_id=src,
            title=f"Story {i}",
            url=f"https://{src}.example.com/s",
            url_normalized=f"https://{src}.example.com/s",
            summary="New bug CVE-2026-55555",
            published_at=NOW,
            language="en",
            type="news",
        )
        db.add(art)
        arts.append(art)
    db.flush()
    on_new_articles(db, arts)
    db.commit()
    assert db.query(CVE).filter(CVE.id == "CVE-2026-55555").count() == 1
    assert arts[0].cluster_id == arts[1].cluster_id is not None


def test_kev_update_reclassifies_articles(db, sources):
    art = add(db, "alpha", "Router bug", 1, "Tracked as CVE-2026-44444")
    db.commit()
    assert art.criticality == "high" and not art.in_kev
    db.get(CVE, "CVE-2026-44444").in_kev = True
    db.commit()
    assert on_kev_changed(db, {"CVE-2026-44444"}) == 1
    db.refresh(art)
    assert art.criticality == "critical" and art.in_kev
