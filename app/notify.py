"""Punto de extensión para notificaciones (fase 2 del producto: correo, Telegram...).

Se invoca con cada artículo nuevo de criticidad `critical`. Hoy solo registra un log; para
añadir un canal basta con implementar `Notifier` y registrarlo en `NOTIFIERS`.
"""

from typing import Protocol

from app.log import get_logger
from app.models import Article

log = get_logger("notify")


class Notifier(Protocol):
    def notify_critical(self, article: Article) -> None: ...


NOTIFIERS: list[Notifier] = []


def on_critical_article(article: Article) -> None:
    log.info(
        "critical_article",
        article_id=article.id,
        source=article.source_id,
        title=article.title,
        in_kev=article.in_kev,
    )
    for notifier in NOTIFIERS:
        try:
            notifier.notify_critical(article)
        except Exception:
            log.exception("notifier_failed", notifier=type(notifier).__name__)
