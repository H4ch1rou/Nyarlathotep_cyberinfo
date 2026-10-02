"""Ingesta periódica de víctimas desde ransomware.live (upsert deduplicado)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.ingest.http import FetchError
from app.log import get_logger
from app.models import AppState, RansomwareVictim, utcnow
from app.ransomware.client import RansomwareLiveClient, RateLimited
from app.ransomware.normalize import VictimData, parse_victim
from app.settings import get_settings

log = get_logger("ransomware.ingest")

STATUS_KEY = "rwlive:status"
LAST_RUN_KEY = "rwlive:last_run"
UPDATABLE = (
    "name",
    "domain",
    "country_code",
    "country_name",
    "sector",
    "group_name",
    "attack_date",
    "description",
    "source_url",
)


@dataclass
class RansomwareRunResult:
    status: str  # ok | not_modified | skipped | rate_limited | error | disabled
    received: int = 0
    created: int = 0
    updated: int = 0
    invalid: int = 0
    error: str | None = None
    created_ids: list[int] = field(default_factory=list)

    def __str__(self) -> str:
        extra = f" error={self.error}" if self.error else ""
        return (
            f"{self.status} recibidas={self.received} nuevas={self.created} "
            f"actualizadas={self.updated} descartadas={self.invalid}{extra}"
        )


def upsert_victims(db: Session, items: list[VictimData]) -> tuple[list[RansomwareVictim], int]:
    """Inserta las nuevas y actualiza las existentes si cambió algún dato. No hace commit."""
    by_key: dict[str, VictimData] = {}
    for item in items:
        by_key.setdefault(item.dedup_key, item)
    existing = {
        v.dedup_key: v
        for v in db.scalars(
            select(RansomwareVictim).where(RansomwareVictim.dedup_key.in_(list(by_key)))
        )
    }
    created: list[RansomwareVictim] = []
    updated = 0
    now = utcnow()
    for key, item in by_key.items():
        row = existing.get(key)
        if row is None:
            row = RansomwareVictim(
                dedup_key=key,
                published_at=item.published_at,
                ingested_at=now,
                updated_at=now,
                **{f: getattr(item, f) for f in UPDATABLE},
            )
            db.add(row)
            created.append(row)
            continue
        changed = False
        for f in UPDATABLE:
            new = getattr(item, f)
            # No se borran datos que ya teníamos si la fuente deja de enviarlos.
            if new in (None, "") and getattr(row, f) not in (None, ""):
                continue
            if getattr(row, f) != new:
                setattr(row, f, new)
                changed = True
        if changed:
            row.updated_at = now
            updated += 1
    db.flush()
    return created, updated


def _save_status(db: Session, result: RansomwareRunResult) -> None:
    payload = {
        "at": utcnow().isoformat(),
        "status": result.status,
        "created": result.created,
        "updated": result.updated,
        "received": result.received,
        "error": result.error,
    }
    for key, value in ((STATUS_KEY, json.dumps(payload)), (LAST_RUN_KEY, payload["at"])):
        row = db.get(AppState, key)
        if row is None:
            db.add(AppState(key=key, value=value))
        else:
            row.value = value
    db.commit()


def load_status(db: Session) -> dict | None:
    row = db.get(AppState, STATUS_KEY)
    return json.loads(row.value) if row and row.value else None


def is_due(db: Session, now: datetime | None = None) -> bool:
    row = db.get(AppState, LAST_RUN_KEY)
    if row is None or not row.value:
        return True
    interval = timedelta(minutes=get_settings().ransomware_live_refresh_minutes)
    return (now or utcnow()) - datetime.fromisoformat(row.value) >= interval - timedelta(seconds=60)


def process_records(db: Session, records: list[dict]) -> RansomwareRunResult:
    parsed = [parse_victim(r) for r in records]
    valid = [p for p in parsed if p is not None]
    created, updated = upsert_victims(db, valid)
    db.commit()
    return RansomwareRunResult(
        status="ok",
        received=len(records),
        created=len(created),
        updated=updated,
        invalid=len(parsed) - len(valid),
        created_ids=[v.id for v in created],
    )


def run_ransomware_ingest(*, force: bool = False, client_factory=RansomwareLiveClient):
    """Job del worker. Sin `force`, respeta RANSOMWARE_LIVE_REFRESH_MINUTES."""
    settings = get_settings()
    if not settings.ransomware_live_enabled:
        return RansomwareRunResult("disabled")
    with SessionLocal() as db:
        if not force and not is_due(db):
            return RansomwareRunResult("skipped")
        started = time.monotonic()
        try:
            with client_factory(db) as client:
                api = client.recent_victims()
            if not api.changed:
                result = RansomwareRunResult("not_modified", received=len(api.records))
            else:
                result = process_records(db, api.records)
        except RateLimited as exc:
            result = RansomwareRunResult("rate_limited", error=str(exc))
        except FetchError as exc:
            db.rollback()
            result = RansomwareRunResult("error", error=str(exc)[:500])
        _save_status(db, result)
        log.info(
            "ransomware_fetched",
            status=result.status,
            received=result.received,
            created=result.created,
            updated=result.updated,
            invalid=result.invalid,
            error=result.error,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return result


def backfill(months: int, *, client_factory=RansomwareLiveClient, sleep=time.sleep) -> list:
    """Carga histórica mes a mes (CLI). Espera entre llamadas para respetar el rate limit."""
    results = []
    today = date.today()
    year, month = today.year, today.month
    with SessionLocal() as db, client_factory(db) as client:
        for i in range(months):
            if i:
                sleep(get_settings().ransomware_live_min_interval_seconds)
            try:
                api = client.victims_by_month(year, month)
                result = process_records(db, api.records)
            except (RateLimited, FetchError) as exc:
                result = RansomwareRunResult("error", error=str(exc))
            results.append((f"{year}-{month:02d}", result))
            month -= 1
            if month == 0:
                year, month = year - 1, 12
    return results
