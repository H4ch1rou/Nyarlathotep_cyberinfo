"""Interfaz de resumen. Fase 1: extracto del feed. Fase 2: Ollama o la API de Claude.

Para añadir un summarizer con IA basta con implementar `Summarizer` y devolverlo en
`get_summarizer()`; el pipeline no necesita cambios.
"""

from dataclasses import dataclass
from typing import Protocol

from app.ingest.normalize import to_plain_text, truncate_words
from app.settings import get_settings


@dataclass(frozen=True)
class SummaryInput:
    title: str
    url: str
    language: str
    feed_summary: str | None  # HTML/texto del feed, no confiable
    page_text: str | None = None  # primer párrafo de la página (solo fuentes scrape)


class Summarizer(Protocol):
    def summarize(self, item: SummaryInput) -> str:
        """Devuelve un resumen en texto plano (sin HTML)."""
        ...


class FeedExcerptSummarizer:
    """Usa la descripción del feed, sanitizada y truncada en un límite de palabra."""

    def __init__(self, max_chars: int = 300):
        self.max_chars = max_chars

    def summarize(self, item: SummaryInput) -> str:
        text = to_plain_text(item.feed_summary)
        if not text and item.page_text:
            text = to_plain_text(item.page_text)
        # Algunos feeds repiten el título como descripción: no aporta.
        if text.strip().lower() == item.title.strip().lower():
            text = ""
        return truncate_words(text, self.max_chars)


def get_summarizer() -> Summarizer:
    return FeedExcerptSummarizer(get_settings().summary_max_chars)
