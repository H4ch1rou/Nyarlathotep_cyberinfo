from datetime import datetime

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.types import UTCDateTime, utcnow


class Source(Base):
    """Fuente sincronizada desde config/sources.yaml (el YAML es la fuente de verdad)."""

    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    site_url: Mapped[str] = mapped_column(String(500))
    feed_url: Mapped[str] = mapped_column(String(500))
    method: Mapped[str] = mapped_column(String(10))  # rss | scrape
    language: Mapped[str] = mapped_column(String(5))
    type: Mapped[str] = mapped_column(String(20))  # news | research | official_alert | community
    region: Mapped[str] = mapped_column(String(10))  # global | chile | latam | es
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    scrape_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Tope de tamaño propio (bytes) para feeds grandes; None = HTTP_MAX_BYTES global.
    max_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Cada cuántos minutos se consulta; None = INGEST_INTERVAL_MINUTES.
    refresh_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Caché HTTP condicional
    etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_modified: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Estado de salud
    last_fetch_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    items_last_fetch: Mapped[int] = mapped_column(Integer, default=0)


class FetchLog(Base):
    __tablename__ = "fetch_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20))  # running | ok | not_modified | error
    new_items: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class IngestRequest(Base):
    """Cola mínima para el botón "Actualizar ahora": el web encola, el worker consume."""

    __tablename__ = "ingest_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    requested_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)


class AppState(Base):
    """Pares clave/valor internos (p. ej. ETag del catálogo KEV)."""

    __tablename__ = "app_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
