"""``/events`` WebSocket (contract §5): hello, fan-out from the bus, ping/pong, idle timeout.

* Bad token → accept, then close with ``4401`` (so browsers can see the code).
* Anything but ``{"type": "ping"}`` from a client → an ``error`` event; the socket stays open.
* No client message for ``idle_timeout_s`` (60 s) → close ``1001``.
* A subscriber whose queue overflows (``voice.level`` is dropped first) → close ``1013``.
"""

from __future__ import annotations

import asyncio
import contextlib

import structlog
from fastapi import APIRouter, WebSocket
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect, WebSocketState

from santro import __version__
from santro.api.deps import services_for
from santro.api.schemas import API_PREFIX, CONTRACT_VERSION, ClientPing
from santro.bus.events import (
    ErrorData,
    ErrorEvent,
    HelloData,
    HelloEvent,
    PongEvent,
)
from santro.config.token import tokens_match

IDLE_TIMEOUT_S = 60.0
CLOSE_UNAUTHORIZED = 4401
CLOSE_IDLE = 1001
CLOSE_OVERFLOW = 1013

log = structlog.get_logger(__name__)
router = APIRouter()


@router.websocket(API_PREFIX + "/events")
async def events(websocket: WebSocket) -> None:
    services = services_for(websocket)
    await websocket.accept()
    if not tokens_match(websocket.query_params.get("token"), services.token):
        log.warning("auth.rejected", path=websocket.url.path, method="WS")
        await websocket.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
        return

    idle_timeout: float = getattr(websocket.app.state, "ws_idle_timeout_s", IDLE_TIMEOUT_S)
    subscription = services.bus.subscribe(name="ws")
    services.presence.connected()
    hello = HelloEvent(
        data=HelloData(
            contract_version=CONTRACT_VERSION,
            server_version=__version__,
            voice=services.voice.status,
            pending_approvals=await services.approvals.pending_count(),
            active_mode=services.modes.info(),
        )
    )
    outbox: asyncio.Queue[str] = asyncio.Queue()

    async def sender() -> None:
        await websocket.send_text(hello.model_dump_json())
        while True:
            bus_next = asyncio.ensure_future(subscription.get())
            direct_next = asyncio.ensure_future(outbox.get())
            done, pending = await asyncio.wait(
                {bus_next, direct_next}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if direct_next in done:
                await websocket.send_text(direct_next.result())
            if bus_next in done:
                try:
                    event = bus_next.result()
                except OverflowError:
                    await websocket.close(code=CLOSE_OVERFLOW, reason="client too slow")
                    return
                await websocket.send_text(event.model_dump_json())
            # A cancelled bus.get() never loses an event: the queue pops only on completion.

    async def receiver() -> None:
        while True:
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=idle_timeout)
            except TimeoutError:
                await websocket.close(code=CLOSE_IDLE, reason="idle timeout")
                return
            try:
                ClientPing.model_validate_json(raw)
            except ValidationError:
                error = ErrorEvent(
                    data=ErrorData(
                        code="validation_error",
                        message='Only {"type": "ping"} is accepted from clients',
                        run_id=None,
                    )
                )
                outbox.put_nowait(error.model_dump_json())
                continue
            outbox.put_nowait(PongEvent().model_dump_json())

    tasks = [asyncio.ensure_future(sender()), asyncio.ensure_future(receiver())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        services.presence.disconnected()
        subscription.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if websocket.client_state == WebSocketState.CONNECTED:
            with contextlib.suppress(RuntimeError):
                await websocket.close()
