"""Agrupación de artículos de distintas fuentes que cubren la misma historia.

Criterio (dentro de una ventana de ±72 h): comparten al menos un CVE, o la similitud de los
títulos normalizados (rapidfuzz token_set_ratio) es ≥ 85. Los títulos con menos de
`min_title_tokens` palabras significativas solo se agrupan por CVE, porque token_set_ratio da
100 cuando un título corto es subconjunto del otro.

Artículo principal del cluster: el de una fuente oficial (official_alert) si existe; si no, el
más antiguo.
"""

import re
from datetime import timedelta
from functools import lru_cache

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.classify.rules import DedupRules, fold
from app.models import Article, Source, StoryCluster

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
STOPWORDS = {
    # en
    "a", "an", "the", "of", "in", "on", "for", "to", "and", "or", "with", "by", "from", "at",
    "is", "are", "as", "its", "it", "new", "how", "after", "over", "via",
    # es
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "en", "y", "o", "con",
    "por", "para", "al", "que", "se", "su", "sus", "lo", "nuevo", "nueva",
}  # fmt: skip


@lru_cache(maxsize=20000)
def normalize_title(title: str) -> str:
    tokens = _NON_ALNUM.sub(" ", fold(title)).split()
    return " ".join(t for t in tokens if t not in STOPWORDS)


def title_similarity(a: str, b: str) -> float:
    return fuzz.token_set_ratio(a, b)


def _cve_ids(article: Article) -> set[str]:
    return {c.id for c in article.cves}


def find_match(db: Session, article: Article, rules: DedupRules) -> tuple[Article, str] | None:
    window = timedelta(hours=rules.window_hours)
    candidates = db.scalars(
        select(Article).where(
            Article.id != article.id,
            Article.source_id != article.source_id,
            Article.published_at >= article.published_at - window,
            Article.published_at <= article.published_at + window,
        )
    ).all()
    if not candidates:
        return None

    cves = _cve_ids(article)
    if cves:
        shared = [c for c in candidates if cves & _cve_ids(c)]
        if shared:
            # Preferir uno que ya esté en un cluster, y luego el más antiguo.
            shared.sort(key=lambda c: (c.cluster_id is None, c.published_at, c.id))
            return shared[0], "cve"

    norm = normalize_title(article.title)
    if len(norm.split()) < rules.min_title_tokens:
        return None
    best: tuple[float, Article] | None = None
    for cand in candidates:
        cand_norm = normalize_title(cand.title)
        if len(cand_norm.split()) < rules.min_title_tokens:
            continue
        score = title_similarity(norm, cand_norm)
        if score >= rules.title_similarity and (best is None or score > best[0]):
            best = (score, cand)
    return (best[1], "title") if best else None


def assign_cluster(db: Session, article: Article, rules: DedupRules) -> StoryCluster | None:
    """Une `article` al cluster de su mejor coincidencia (o crea uno). Devuelve el cluster."""
    if article.cluster_id is not None:
        return article.cluster
    match = find_match(db, article, rules)
    if match is None:
        article.is_cluster_primary = True
        return None
    other, _reason = match
    cluster = other.cluster
    if cluster is None:
        cluster = StoryCluster()
        db.add(cluster)
        db.flush()
        other.cluster = cluster
    article.cluster = cluster
    db.flush()
    elect_primary(db, cluster)
    return cluster


def elect_primary(db: Session, cluster: StoryCluster) -> Article:
    members = db.scalars(select(Article).join(Source).where(Article.cluster_id == cluster.id)).all()
    primary = min(
        members,
        key=lambda a: (a.source.type != "official_alert", a.published_at, a.id),
    )
    for m in members:
        m.is_cluster_primary = m.id == primary.id
    return primary
