"""In-process, typed, async pub/sub with backpressure.

``publish`` never blocks the publisher: each subscriber has a bounded queue. When a queue is
full, ``voice.level`` events are dropped first (new ones are discarded, old ones evicted); if the
queue is full of anything else the subscriber is marked *overflowed* and must reconnect.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Callable

import structlog

from santro.bus.events import AnyEvent, EventBase

DEFAULT_QUEUE_SIZE = 1000
DROPPABLE_TYPES = frozenset({"voice.level"})

log = structlog.get_logger(__name__)


class Subscription:
    """One consumer's bounded queue of events."""

    def __init__(
        self,
        bus: EventBus,
        maxsize: int,
        predicate: Callable[[EventBase], bool] | None,
        name: str,
    ) -> None:
        self._bus = bus
        self._queue: deque[EventBase] = deque()
        self._maxsize = maxsize
        self._predicate = predicate
        self._ready = asyncio.Event()
        self.name = name
        self.overflowed = False
        self.dropped = 0
        self.closed = False

    def offer(self, event: EventBase) -> None:
        if self.closed or self.overflowed:
            return
        if self._predicate is not None and not self._predicate(event):
            return
        if len(self._queue) >= self._maxsize:
            if _type(event) in DROPPABLE_TYPES:
                self.dropped += 1
                return
            if not self._evict_droppable():
                self.overflowed = True
                self._ready.set()
                log.warning("bus.subscriber_overflow", subscriber=self.name)
                return
        self._queue.append(event)
        self._ready.set()

    def _evict_droppable(self) -> bool:
        for index, queued in enumerate(self._queue):
            if _type(queued) in DROPPABLE_TYPES:
                del self._queue[index]
                self.dropped += 1
                return True
        return False

    async def get(self) -> EventBase:
        """Next event. Raises :class:`OverflowError` once the subscriber has overflowed."""
        while not self._queue:
            if self.overflowed:
                raise OverflowError(self.name)
            if self.closed:
                raise asyncio.CancelledError
            self._ready.clear()
            await self._ready.wait()
        return self._queue.popleft()

    def recover(self) -> None:
        """Start over after an overflow: the backlog is lost, new events arrive again. For
        consumers inside the core, which nobody reconnects."""
        self._queue.clear()
        self.overflowed = False

    def pending(self) -> int:
        return len(self._queue)

    def close(self) -> None:
        self.closed = True
        self._ready.set()
        self._bus.unsubscribe(self)

    async def __aiter__(self) -> AsyncIterator[EventBase]:
        while True:
            yield await self.get()


def _type(event: EventBase) -> str:
    return str(getattr(event, "type", ""))


class EventBus:
    """Fan-out to every :class:`Subscription`."""

    def __init__(self) -> None:
        self._subscribers: set[Subscription] = set()

    def subscribe(
        self,
        *,
        maxsize: int = DEFAULT_QUEUE_SIZE,
        predicate: Callable[[EventBase], bool] | None = None,
        name: str = "subscriber",
    ) -> Subscription:
        subscription = Subscription(self, maxsize, predicate, name)
        self._subscribers.add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        self._subscribers.discard(subscription)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, event: AnyEvent | EventBase) -> None:
        for subscription in list(self._subscribers):
            subscription.offer(event)
