"""Catálogo KEV de CISA (Known Exploited Vulnerabilities). No se muestra como noticia: se usa
para la criticidad. Devuelve los CVEs cuyo estado KEV cambió para reclasificar artículos."""

import json
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ingest.http import FetchError, SafeFetcher
from app.log import get_logger
from app.models import CVE, AppState
from app.settings import get_settings

log = get_logger("ingest.kev")

_ETAG_KEY = "kev_etag"
_LM_KEY = "kev_last_modified"


@dataclass
class KevResult:
    status: str  # ok | not_modified | error
    total: int = 0
    changed: set[str] = field(default_factory=set)
    error: str | None = None

    def __str__(self) -> str:
        if self.status == "error":
            return f"error: {self.error}"
        return f"{self.status} total={self.total} cambios={len(self.changed)}"


def _state(db: Session, key: str) -> str | None:
    row = db.get(AppState, key)
    return row.value if row else None


def _set_state(db: Session, key: str, value: str | None) -> None:
    row = db.get(AppState, key)
    if row is None:
        db.add(AppState(key=key, value=value))
    else:
        row.value = value


def parse_kev(content: bytes) -> dict[str, date | None]:
    data = json.loads(content)
    catalog: dict[str, date | None] = {}
    for vuln in data.get("vulnerabilities", []):
        cve_id = str(vuln.get("cveID", "")).strip().upper()
        if not cve_id.startswith("CVE-"):
            continue
        added = vuln.get("dateAdded")
        try:
            catalog[cve_id] = date.fromisoformat(added) if added else None
        except ValueError:
            catalog[cve_id] = None
    if not catalog:
        raise ValueError("Catálogo KEV vacío o con formato inesperado")
    return catalog


def apply_kev(db: Session, catalog: dict[str, date | None]) -> set[str]:
    """Sincroniza la tabla CVE con el catálogo. Devuelve los CVEs que cambiaron de estado."""
    changed: set[str] = set()
    existing = {c.id: c for c in db.scalars(select(CVE))}
    for cve_id, added in catalog.items():
        row = existing.get(cve_id)
        if row is None:
            db.add(CVE(id=cve_id, in_kev=True, kev_date_added=added))
            changed.add(cve_id)
        elif not row.in_kev or row.kev_date_added != added:
            if not row.in_kev:
                changed.add(cve_id)
            row.in_kev = True
            row.kev_date_added = added
    for cve_id, row in existing.items():
        if row.in_kev and cve_id not in catalog:
            row.in_kev = False
            row.kev_date_added = None
            changed.add(cve_id)
    db.commit()
    return changed


def update_kev(db: Session, fetcher: SafeFetcher) -> KevResult:
    settings = get_settings()
    try:
        res = fetcher.get(
            settings.kev_url,
            accept="application/json",
            etag=_state(db, _ETAG_KEY),
            last_modified=_state(db, _LM_KEY),
        )
        if res.not_modified:
            log.info("kev_not_modified")
            return KevResult("not_modified")
        catalog = parse_kev(res.content)
        changed = apply_kev(db, catalog)
        _set_state(db, _ETAG_KEY, res.headers.get("etag"))
        _set_state(db, _LM_KEY, res.headers.get("last-modified"))
        db.commit()
        log.info("kev_updated", total=len(catalog), changed=len(changed))
        return KevResult("ok", total=len(catalog), changed=changed)
    except (FetchError, ValueError) as exc:
        db.rollback()
        log.error("kev_failed", error=str(exc))
        return KevResult("error", error=str(exc))
