"""Clasificador por reglas: categorías, CVEs, criticidad y región."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.classify.rules import CompiledRules, fold, get_rules
from app.models import CRITICALITY_RANK, CVE, Article, Category

CVE_RE = re.compile(r"CVE-\d{4}-\d{4,}", re.IGNORECASE)
# Guiones tipográficos que algunos feeds usan dentro de "CVE‑2024‑1234".
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")


def extract_cves(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for match in CVE_RE.findall(text.translate(_DASHES)):
        seen.setdefault(match.upper(), None)
    return list(seen)


@dataclass
class Classification:
    categories: list[str] = field(default_factory=list)  # slugs
    cves: list[str] = field(default_factory=list)
    criticality: str = "normal"
    in_kev: bool = False
    region: str = "global"


class Classifier:
    def __init__(self, rules: CompiledRules, is_in_kev: Callable[[str], bool]):
        self.rules = rules
        self.is_in_kev = is_in_kev

    def classify(
        self, title: str, summary: str, source_type: str, source_region: str
    ) -> Classification:
        text = f"{title}\n{summary}"
        folded = fold(text.translate(_DASHES))
        result = Classification(region=source_region)

        result.cves = extract_cves(text)
        result.categories = [
            rule.slug for rule, pattern in self.rules.categories if pattern.search(folded)
        ]
        if result.cves and "vulnerabilidad" not in result.categories:
            result.categories.append("vulnerabilidad")
        if not result.categories:
            result.categories = [self.rules.default_category.slug]

        result.in_kev = any(self.is_in_kev(c) for c in result.cves)
        critical_hit = self.rules.critical is not None and self.rules.critical.search(folded)
        high_hit = self.rules.high is not None and self.rules.high.search(folded)
        if result.in_kev or critical_hit:
            result.criticality = "critical"
        elif result.cves or source_type == "official_alert" or high_hit:
            result.criticality = "high"

        if source_region != "chile":
            for region, pattern in self.rules.regions:
                if pattern.search(folded):
                    # Una fuente LATAM puede refinarse a Chile, pero nunca degradarse a otra.
                    if source_region == "latam" and region != "chile":
                        break
                    result.region = region
                    break
        return result


def kev_lookup(db: Session) -> Callable[[str], bool]:
    kev_ids = set(db.scalars(select(CVE.id).where(CVE.in_kev.is_(True))))
    return kev_ids.__contains__


def build_classifier(db: Session, rules: CompiledRules | None = None) -> Classifier:
    rules = rules or get_rules()
    ensure_categories(db, rules)
    return Classifier(rules, kev_lookup(db))


def ensure_categories(db: Session, rules: CompiledRules) -> None:
    wanted = {c.slug: c.name for c, _ in rules.categories}
    wanted[rules.default_category.slug] = rules.default_category.name
    existing = {c.slug: c for c in db.scalars(select(Category))}
    for slug, name in wanted.items():
        if slug not in existing:
            db.add(Category(slug=slug, name=name))
        elif existing[slug].name != name:
            existing[slug].name = name
    db.flush()


def apply_classification(db: Session, article: Article, clf: Classifier) -> Classification:
    result = clf.classify(
        article.title, article.summary or "", article.source.type, article.source.region
    )
    by_slug = {
        c.slug: c for c in db.scalars(select(Category).where(Category.slug.in_(result.categories)))
    }
    article.categories = [by_slug[s] for s in result.categories if s in by_slug]
    article.cves = _get_or_create_cves(db, result.cves)
    article.criticality = result.criticality
    article.criticality_rank = CRITICALITY_RANK[result.criticality]
    article.in_kev = result.in_kev
    article.region = result.region
    return result


def _get_or_create_cves(db: Session, ids: Iterable[str]) -> list[CVE]:
    ids = list(ids)
    if not ids:
        return []
    found = {c.id: c for c in db.scalars(select(CVE).where(CVE.id.in_(ids)))}
    out = []
    created = False
    for cve_id in ids:
        cve = found.get(cve_id)
        if cve is None:
            cve = CVE(id=cve_id, in_kev=False)
            db.add(cve)
            found[cve_id] = cve
            created = True
        out.append(cve)
    if created:
        # autoflush está desactivado: sin esto, otro artículo del mismo lote con el mismo CVE
        # nuevo no lo vería en la consulta e intentaría insertarlo de nuevo.
        db.flush()
    return out
