"""Cliente de la API pública de ransomware.live.

- Sin API key: API v2 (https://api.ransomware.live/v2, 1 petición/min por endpoint).
- Con RANSOMWARE_LIVE_API_KEY: API PRO (https://api-pro.ransomware.live, cabecera X-API-KEY).

Usa el SafeFetcher de la ingesta (allowlist, anti-SSRF, timeouts, tamaño máximo, User-Agent
identificable). El estado de rate limit, caché y backoff se guarda en AppState para que
sobreviva a reinicios del worker.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from app.ingest.http import FetchError, HostPolicy, SafeFetcher
from app.log import get_logger
from app.models import AppState, utcnow
from app.settings import Settings, get_settings

log = get_logger("ransomware.client")

STATE_PREFIX = "rwlive:"
MAX_RESPONSE_BYTES = 20 * 1024 * 1024


def backoff_until(db: Session) -> datetime | None:
    """Fin del backoff vigente tras errores 429/5xx (None si se puede consultar)."""
    row = db.get(AppState, STATE_PREFIX + "backoff_until")
    until = datetime.fromisoformat(row.value) if row and row.value else None
    return until if until and until > utcnow() else None


class RateLimited(Exception):
    """Aún no se puede llamar a este endpoint (rate limit propio o backoff vigente)."""

    def __init__(self, until: datetime):
        super().__init__(f"no consultar antes de {until.isoformat()}")
        self.until = until


@dataclass
class ApiResult:
    records: list[dict]
    changed: bool  # False si el payload es idéntico al de la consulta anterior (caché)


class RansomwareLiveClient:
    def __init__(self, db: Session, settings: Settings | None = None, fetcher=None):
        self.db = db
        self.settings = settings or get_settings()
        s = self.settings
        self.pro = bool(s.ransomware_live_api_key.get_secret_value())
        self.base_url = s.ransomware_live_pro_base_url if self.pro else s.ransomware_live_base_url
        self.base_url = self.base_url.rstrip("/")
        self._own_fetcher = fetcher is None
        self.fetcher = fetcher or SafeFetcher(HostPolicy.from_urls([self.base_url]))

    def close(self) -> None:
        if self._own_fetcher:
            self.fetcher.close()

    def __enter__(self) -> RansomwareLiveClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- Endpoints -----------------------------------------------------------------------------
    def recent_victims(self) -> ApiResult:
        return self._get("/victims/recent" if self.pro else "/recentvictims")

    def victims_by_month(self, year: int, month: int) -> ApiResult:
        if self.pro:
            return self._get(f"/victims/?year={year}&month={month:02d}")
        return self._get(f"/victims/{year}/{month:02d}")

    # --- Estado persistente --------------------------------------------------------------------
    def _state(self, key: str) -> str | None:
        row = self.db.get(AppState, STATE_PREFIX + key)
        return row.value if row else None

    def _set_state(self, key: str, value: str | None) -> None:
        row = self.db.get(AppState, STATE_PREFIX + key)
        if row is None:
            self.db.add(AppState(key=STATE_PREFIX + key, value=value))
        else:
            row.value = value
        self.db.commit()

    def _time_state(self, key: str) -> datetime | None:
        value = self._state(key)
        return datetime.fromisoformat(value) if value else None

    def backoff_until(self) -> datetime | None:
        return backoff_until(self.db)

    def _register_failure(self, retry_after: int | None) -> datetime:
        s = self.settings
        failures = int(self._state("failures") or 0) + 1
        minutes = min(
            s.ransomware_live_backoff_base_minutes * 2 ** (failures - 1),
            s.ransomware_live_backoff_max_minutes,
        )
        if retry_after:
            minutes = max(minutes, retry_after / 60)
        until = utcnow() + timedelta(minutes=minutes)
        self._set_state("failures", str(failures))
        self._set_state("backoff_until", until.isoformat())
        return until

    def _register_success(self) -> None:
        if self._state("failures") not in (None, "0"):
            self._set_state("failures", "0")
        if self._state("backoff_until"):
            self._set_state("backoff_until", None)

    # --- Llamada -------------------------------------------------------------------------------
    def _get(self, path: str) -> ApiResult:
        now = utcnow()
        if until := self.backoff_until():
            raise RateLimited(until)
        endpoint = urlsplit(path).path
        last_call = self._time_state(f"last_call:{endpoint}")
        min_gap = timedelta(seconds=self.settings.ransomware_live_min_interval_seconds)
        if last_call and now - last_call < min_gap:
            raise RateLimited(last_call + min_gap)

        self._set_state(f"last_call:{endpoint}", now.isoformat())
        key = self.settings.ransomware_live_api_key.get_secret_value()
        headers = {"X-API-KEY": key} if self.pro else None
        try:
            res = self.fetcher.get(
                self.base_url + path,
                accept="application/json",
                extra_headers=headers,
                max_bytes=MAX_RESPONSE_BYTES,
            )
        except FetchError as exc:
            if exc.status == 429 or exc.status is None or exc.status >= 500:
                until = self._register_failure(None)
                log.warning("ransomware_live_backoff", path=path, error=str(exc), until=str(until))
            raise

        try:
            data = json.loads(res.content)
        except ValueError as exc:
            self._register_failure(None)
            raise FetchError(f"Respuesta no JSON de ransomware.live: {exc}") from exc
        records = data.get("victims", data) if isinstance(data, dict) else data
        if not isinstance(records, list):
            raise FetchError("Formato inesperado en la respuesta de ransomware.live")
        self._register_success()

        digest = hashlib.sha256(res.content).hexdigest()
        changed = self._state(f"digest:{path}") != digest
        if changed:
            self._set_state(f"digest:{path}", digest)
        return ApiResult(records=[r for r in records if isinstance(r, dict)], changed=changed)
