"""Carga y validación de config/sources.yaml y sincronización con la tabla `sources`."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, HttpUrl, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.log import get_logger
from app.models import Source
from app.settings import get_settings

log = get_logger("ingest.sources")


class ScrapeConfig(BaseModel):
    list_selector: str = ""
    title_selector: str = ""
    link_selector: str = ""
    summary_selector: str = ""
    date_selector: str = ""
    # Zona horaria de las fechas sin offset publicadas por el sitio (p. ej. America/Santiago).
    timezone: str | None = None
    # Si el listado no trae resumen, visitar el artículo y usar su primer párrafo.
    fetch_article_summary: bool = True


class SourceConfig(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")
    name: str
    site_url: HttpUrl
    feed_url: HttpUrl
    method: Literal["rss", "scrape"] = "rss"
    language: Literal["en", "es"]
    type: Literal["news", "research", "official_alert", "community"]
    region: Literal["global", "chile", "latam", "es"] = "global"
    enabled: bool = True
    # Hosts adicionales a los que se permite redirigir (por defecto, los de site/feed_url).
    allowed_hosts: list[str] = Field(default_factory=list)
    # Tope de tamaño propio para feeds con contenido completo (máx. 25 MB).
    max_bytes: int | None = Field(default=None, gt=0, le=25 * 1024 * 1024)
    # Cada cuántos minutos consultar la fuente (5 min a 24 h). Sin valor: INGEST_INTERVAL_MINUTES.
    refresh_minutes: int | None = Field(default=None, ge=5, le=1440)
    scrape: ScrapeConfig | None = None

    @model_validator(mode="after")
    def _scrape_requires_selectors(self):
        if self.method == "scrape" and (self.scrape is None or not self.scrape.list_selector):
            raise ValueError(f"{self.id}: method=scrape requiere scrape.list_selector")
        return self


def load_sources(path: Path | None = None) -> list[SourceConfig]:
    path = path or get_settings().sources_file
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or []
    if not isinstance(data, list):
        raise ValueError("sources.yaml debe ser una lista de fuentes")
    sources, ids = [], set()
    for raw in data:
        try:
            cfg = SourceConfig.model_validate(raw)
        except ValidationError as exc:
            raise ValueError(f"Fuente inválida en {path}: {exc}") from exc
        if cfg.id in ids:
            raise ValueError(f"id de fuente duplicado: {cfg.id}")
        ids.add(cfg.id)
        sources.append(cfg)
    return sources


def sync_sources(db: Session, configs: list[SourceConfig] | None = None) -> dict[str, int]:
    """El YAML es la fuente de verdad. Las fuentes que desaparecen del YAML se deshabilitan
    (no se borran, para conservar sus artículos)."""
    configs = configs if configs is not None else load_sources()
    existing = {s.id: s for s in db.scalars(select(Source))}
    created = updated = disabled = 0
    seen = set()
    for cfg in configs:
        seen.add(cfg.id)
        values = {
            "name": cfg.name,
            "site_url": str(cfg.site_url),
            "feed_url": str(cfg.feed_url),
            "method": cfg.method,
            "language": cfg.language,
            "type": cfg.type,
            "region": cfg.region,
            "enabled": cfg.enabled,
            "scrape_config": cfg.scrape.model_dump() if cfg.scrape else None,
            "max_bytes": cfg.max_bytes,
            "refresh_minutes": cfg.refresh_minutes,
        }
        src = existing.get(cfg.id)
        if src is None:
            db.add(Source(id=cfg.id, **values))
            created += 1
            continue
        if src.feed_url != values["feed_url"]:
            src.etag = src.last_modified = None
        changed = False
        for key, value in values.items():
            if getattr(src, key) != value:
                setattr(src, key, value)
                changed = True
        updated += int(changed)
    for sid, src in existing.items():
        if sid not in seen and src.enabled:
            src.enabled = False
            disabled += 1
    db.commit()
    result = {"created": created, "updated": updated, "disabled": disabled}
    log.info("sources_synced", **result)
    return result
