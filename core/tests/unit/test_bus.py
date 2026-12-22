from __future__ import annotations

import asyncio

import pytest

from santro.bus import EventBus
from santro.bus.events import (
    PongEvent,
    VoiceLevelData,
    VoiceLevelEvent,
    VoiceStateData,
    VoiceStateEvent,
)


def level() -> VoiceLevelEvent:
    return VoiceLevelEvent(data=VoiceLevelData(rms=0.5, source="mic"))


def state() -> VoiceStateEvent:
    return VoiceStateEvent(data=VoiceStateData(state="idle"))


async def test_fan_out_in_order() -> None:
    bus = EventBus()
    one, two = bus.subscribe(name="one"), bus.subscribe(name="two")
    events = [state(), PongEvent(), state()]
    for event in events:
        bus.publish(event)
    for sub in (one, two):
        assert [(await sub.get()).id for _ in events] == [e.id for e in events]


async def test_predicate_filters() -> None:
    bus = EventBus()
    sub = bus.subscribe(predicate=lambda e: getattr(e, "type", "") == "pong")
    bus.publish(state())
    bus.publish(PongEvent())
    assert (await sub.get()).type == "pong"  # type: ignore[attr-defined]
    assert sub.pending() == 0


async def test_full_queue_drops_voice_level_first() -> None:
    bus = EventBus()
    sub = bus.subscribe(maxsize=3)
    bus.publish(level())
    bus.publish(state())
    bus.publish(state())
    bus.publish(level())  # full: the new level is dropped
    assert sub.dropped == 1 and sub.pending() == 3
    bus.publish(state())  # full: the queued level is evicted to make room
    assert sub.dropped == 2 and not sub.overflowed
    types = [(await sub.get()).type for _ in range(3)]  # type: ignore[attr-defined]
    assert types == ["voice.state", "voice.state", "voice.state"]


async def test_overflow_without_droppable_events() -> None:
    bus = EventBus()
    sub = bus.subscribe(maxsize=2)
    for _ in range(3):
        bus.publish(state())
    assert sub.overflowed
    await sub.get()
    await sub.get()
    with pytest.raises(OverflowError):
        await sub.get()


async def test_get_waits_and_close_unsubscribes() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    waiter = asyncio.create_task(sub.get())
    await asyncio.sleep(0)
    bus.publish(PongEvent())
    assert (await waiter).type == "pong"  # type: ignore[attr-defined]
    sub.close()
    assert bus.subscriber_count == 0
    bus.publish(PongEvent())
    assert sub.pending() == 0


async def test_cancelled_get_loses_nothing() -> None:
    bus = EventBus()
    sub = bus.subscribe()
    waiter = asyncio.create_task(sub.get())
    await asyncio.sleep(0)
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)
    bus.publish(PongEvent())
    assert (await sub.get()).type == "pong"  # type: ignore[attr-defined]


async def test_recover_after_an_overflow() -> None:
    bus = EventBus()
    sub = bus.subscribe(maxsize=1)
    bus.publish(state())
    bus.publish(state())
    assert sub.overflowed
    sub.recover()
    assert sub.pending() == 0
    bus.publish(PongEvent())
    assert (await sub.get()).type == "pong"  # type: ignore[attr-defined]
