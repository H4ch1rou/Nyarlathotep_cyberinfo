from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.source import Source
from app.models.types import UTCDateTime, utcnow

CRITICALITIES = ("critical", "high", "normal")
CRITICALITY_RANK = {"critical": 3, "high": 2, "normal": 1}
SOURCE_TYPES = ("news", "research", "official_alert", "community")
REGIONS = ("global", "chile", "latam", "es")

article_category = Table(
    "article_category",
    Base.metadata,
    Column("article_id", ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True),
    Column("category_id", ForeignKey("categories.id", ondelete="CASCADE"), primary_key=True),
)

article_cve = Table(
    "article_cve",
    Base.metadata,
    Column("article_id", ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True),
    Column("cve_id", ForeignKey("cves.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)


class CVE(Base):
    __tablename__ = "cves"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # p. ej. CVE-2024-3400
    in_kev: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    kev_date_added: Mapped[date | None] = mapped_column(Date, nullable=True)


class StoryCluster(Base):
    """Agrupa artículos de distintas fuentes que cubren la misma historia.

    El artículo principal se marca con Article.is_cluster_primary.
    """

    __tablename__ = "story_clusters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    articles: Mapped[list["Article"]] = relationship(back_populates="cluster")


class Article(Base):
    __tablename__ = "articles"
    __table_args__ = (Index("ix_articles_cluster_primary", "cluster_id", "is_cluster_primary"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(500))
    url: Mapped[str] = mapped_column(String(2000))
    url_normalized: Mapped[str] = mapped_column(String(2000), unique=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    ingested_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    language: Mapped[str] = mapped_column(String(5))
    type: Mapped[str] = mapped_column(String(20), index=True)
    criticality: Mapped[str] = mapped_column(String(10), default="normal", index=True)
    criticality_rank: Mapped[int] = mapped_column(Integer, default=1, index=True)
    in_kev: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    region: Mapped[str] = mapped_column(String(10), default="global", index=True)
    cluster_id: Mapped[int | None] = mapped_column(
        ForeignKey("story_clusters.id", ondelete="SET NULL"), nullable=True
    )
    is_cluster_primary: Mapped[bool] = mapped_column(Boolean, default=True)

    source: Mapped[Source] = relationship(lazy="joined")
    categories: Mapped[list[Category]] = relationship(secondary=article_category, lazy="selectin")
    cves: Mapped[list[CVE]] = relationship(secondary=article_cve, lazy="selectin")
    cluster: Mapped[StoryCluster | None] = relationship(back_populates="articles")


class UserArticleState(Base):
    __tablename__ = "user_article_state"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    is_favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    # Sin uso en la UI desde que se quitó "Descartar"; se conserva para no migrar datos.
    is_dismissed: Mapped[bool] = mapped_column(Boolean, default=False)
    # Primera vez que el usuario la leyó (al abrir el link o marcarla); None si no leída.
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
