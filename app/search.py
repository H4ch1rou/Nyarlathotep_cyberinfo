"""Búsqueda de texto libre: FTS5 en SQLite, ILIKE como alternativa portable (PostgreSQL)."""

import re

from sqlalchemy import ColumnElement, and_, false, or_, select, text
from sqlalchemy.orm import Session

from app.classify.classifier import CVE_RE
from app.db import is_sqlite
from app.models import Article, article_cve

_TOKEN = re.compile(r"\w+", re.UNICODE)
MAX_TERMS = 8


def search_terms(query: str) -> list[str]:
    return _TOKEN.findall(query)[:MAX_TERMS]


def fts_match_expression(query: str) -> str | None:
    """Convierte texto libre en una expresión MATCH segura: cada término entre comillas
    (sin operadores FTS controlables por el usuario) y prefijo en el último."""
    terms = search_terms(query)
    if not terms:
        return None
    quoted = [f'"{t}"' for t in terms]
    quoted[-1] += "*"
    return " ".join(quoted)


def cve_condition(cve_ids: list[str]) -> ColumnElement[bool]:
    return Article.id.in_(select(article_cve.c.article_id).where(article_cve.c.cve_id.in_(cve_ids)))


def text_condition(db: Session, query: str) -> ColumnElement[bool] | None:
    """Condición WHERE para la búsqueda. Si la consulta contiene CVEs, filtra por ellos."""
    query = query.strip()
    if not query:
        return None
    cves = [c.upper() for c in CVE_RE.findall(query)]
    if cves:
        rest = CVE_RE.sub(" ", query)
        cond = cve_condition(cves)
        extra = text_condition(db, rest) if search_terms(rest) else None
        return and_(cond, extra) if extra is not None else cond
    if is_sqlite(db):
        expr = fts_match_expression(query)
        if expr is None:
            return false()
        return Article.id.in_(
            select(text("rowid"))
            .select_from(text("article_fts"))
            .where(text("article_fts MATCH :fts_q").bindparams(fts_q=expr))
        )
    terms = search_terms(query)
    if not terms:
        return false()
    return and_(
        *[or_(Article.title.ilike(f"%{t}%"), Article.summary.ilike(f"%{t}%")) for t in terms]
    )
