from datetime import datetime

from sqlalchemy import Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.types import UTCDateTime, utcnow


class RansomwareVictim(Base):
    """Víctima publicada en el muro de un grupo de ransomware, según ransomware.live.

    Solo metadatos públicos: nunca se guardan enlaces .onion, capturas del sitio de filtración,
    muestras ni archivos filtrados.
    """

    __tablename__ = "ransomware_victims"
    __table_args__ = (
        Index("ix_rw_victims_country", "country_code"),
        Index("ix_rw_victims_sector", "sector"),
        Index("ix_rw_victims_group", "group_name"),
        Index("ix_rw_victims_published", "published_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # sha256(nombre normalizado | grupo normalizado | fecha de publicación)
    dedup_key: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(300))
    domain: Mapped[str | None] = mapped_column(String(253), nullable=True)
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    country_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    sector: Mapped[str | None] = mapped_column(String(120), nullable=True)
    group_name: Mapped[str] = mapped_column(String(120))
    # Fecha en que el grupo lo publicó en su muro (ransomware.live: "discovered").
    published_at: Mapped[datetime] = mapped_column(UTCDateTime)
    # Fecha estimada del ataque, si la fuente la distingue de la publicación ("attackdate").
    attack_date: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    # Ficha en ransomware.live (https). Nunca una URL del sitio del grupo.
    source_url: Mapped[str] = mapped_column(String(1000))
    ingested_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
