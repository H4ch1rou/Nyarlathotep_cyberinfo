from dataclasses import dataclass
from datetime import datetime


@dataclass
class RawItem:
    """Ítem extraído de un feed o una página, antes de sanitizar."""

    title: str
    url: str
    summary: str | None = None
    published_at: datetime | None = None
