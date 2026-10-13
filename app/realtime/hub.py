"""Publisher central de cada proceso web.

La ingesta corre en el contenedor `worker` y las conexiones SSE en los procesos `web`, así que
un broker en memoria no puede recibir eventos directamente del pipeline. La BD actúa como
registro de eventos: el publisher (`ArticleChangeFeed`) consulta `max(articles.id)` cada
`SSE_POLL_SECONDS` y, si creció, publica `NewArticles` en el broker local. Hay una sola consulta
por proceso, sin importar cuántas conexiones haya abiertas.

Con Redis, el worker publicaría `NewArticles` tras cada commit y este feed se reemplazaría por
un suscriptor del canal; el resto no cambia.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Hashable

from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from app.db import SessionLocal
from app.log import get_logger
from app.models import Article
from app.realtime.broker import Broker, InMemoryBroker, NewArticles
from app.settings import get_settings

log = get_logger("realtime.hub")


def current_max_article_id() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.max(Article.id))) or 0


class ArticleChangeFeed:
    def __init__(self, broker: Broker, poll_seconds: float):
        self.broker = broker
        self.poll_seconds = poll_seconds
        self.last_seen: int | None = None
        self._task: asyncio.Task | None = None

    def ensure_started(self) -> None:
        loop = asyncio.get_running_loop()
        if self._task is None or self._task.done() or self._task.get_loop() is not loop:
            self._task = loop.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def poll_once(self) -> int | None:
        """Una vuelta del publisher; devuelve el max_id publicado (o None si no hubo cambios)."""
        max_id = await run_in_threadpool(current_max_article_id)
        if self.last_seen is None:
            self.last_seen = max_id
            return None
        if max_id > self.last_seen:
            self.last_seen = max_id
            await self.broker.publish(NewArticles(max_id))
            log.info(
                "realtime_new_articles", max_id=max_id, subscribers=self.broker.subscriber_count
            )
            return max_id
        return None

    async def _run(self) -> None:
        while True:
            try:
                await self.poll_once()
            except Exception:
                log.exception("realtime_poll_failed")
            await asyncio.sleep(self.poll_seconds)


class ConnectionLimiter:
    """Conexiones SSE abiertas por cliente (usuario o IP anónima), por proceso web."""

    def __init__(self, max_per_user: int):
        self.max_per_user = max_per_user
        self._counts: dict[Hashable, int] = {}

    def acquire(self, user_id: Hashable) -> bool:
        if self._counts.get(user_id, 0) >= self.max_per_user:
            return False
        self._counts[user_id] = self._counts.get(user_id, 0) + 1
        return True

    def release(self, user_id: Hashable) -> None:
        remaining = self._counts.get(user_id, 0) - 1
        if remaining > 0:
            self._counts[user_id] = remaining
        else:
            self._counts.pop(user_id, None)

    def count(self, user_id: Hashable) -> int:
        return self._counts.get(user_id, 0)


class RealtimeHub:
    def __init__(self):
        s = get_settings()
        self.broker: Broker = InMemoryBroker(queue_size=s.sse_queue_size)
        self.feed = ArticleChangeFeed(self.broker, s.sse_poll_seconds)
        self.limiter = ConnectionLimiter(s.sse_max_connections_per_user)

    def subscribe(self):
        self.feed.ensure_started()
        return self.broker.subscribe()

    def unsubscribe(self, sub) -> None:
        self.broker.unsubscribe(sub)

    async def shutdown(self) -> None:
        await self.feed.stop()


_hub: RealtimeHub | None = None


def get_hub() -> RealtimeHub:
    global _hub
    if _hub is None:
        _hub = RealtimeHub()
    return _hub


def reset_hub() -> None:
    """Solo para tests."""
    global _hub
    _hub = None
