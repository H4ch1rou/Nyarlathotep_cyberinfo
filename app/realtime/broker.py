"""Broker de eventos en tiempo real.

`Broker` es la interfaz: publicar un evento y suscribirse a ellos. `InMemoryBroker` reparte cada
evento a una `asyncio.Queue` por conexión SSE dentro de un proceso web. Para pasar a Redis
pub/sub basta con otra implementación de `Broker` (publish → PUBLISH, subscribe → SUBSCRIBE en
una tarea que alimenta las colas locales): el endpoint SSE y el frontend no cambian.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Protocol

from app.log import get_logger

log = get_logger("realtime.broker")


@dataclass(frozen=True)
class NewArticles:
    """Hay artículos nuevos con id <= `max_id`. Cada conexión consulta los que le interesan
    según sus filtros (los ids de artículo son crecientes y sirven de id de evento SSE)."""

    max_id: int


@dataclass(eq=False)
class Subscription:
    queue: asyncio.Queue
    # Si la cola se llenó se perdieron eventos: la conexión debe resincronizar desde la BD.
    lagged: bool = False
    closed: bool = field(default=False)

    async def get(self, timeout: float | None = None):
        if timeout is None:
            return await self.queue.get()
        return await asyncio.wait_for(self.queue.get(), timeout)


class Broker(Protocol):
    async def publish(self, event: NewArticles) -> None: ...

    def subscribe(self) -> Subscription: ...

    def unsubscribe(self, sub: Subscription) -> None: ...

    @property
    def subscriber_count(self) -> int: ...


class InMemoryBroker:
    def __init__(self, queue_size: int = 100):
        self.queue_size = queue_size
        self._subs: set[Subscription] = set()

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    def subscribe(self) -> Subscription:
        sub = Subscription(asyncio.Queue(maxsize=self.queue_size))
        self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        sub.closed = True
        self._subs.discard(sub)

    async def publish(self, event: NewArticles) -> None:
        for sub in list(self._subs):
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                # Cliente lento: no bloqueamos al resto. Al despertar resincroniza por BD.
                sub.lagged = True
