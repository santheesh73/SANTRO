"""Scripted LLM for tests and ``--fake`` evals: deterministic, offline, streams like a real model.

    fake = FakeLLM()
    fake.push(FakeTurn(tool_calls=[("echo.say", {"text": "hi"})]))   # first main call
    fake.push(FakeTurn(text="Done."))                                 # second main call
    fake.push(FakeTurn(text='{"route": "agent"}'), role="router")
    fake.push(FakeTurn(text='{"facts": []}'), role="memory")            # memory-writer extraction

Queues: ``router`` (router-role calls), ``memory`` (JSON-mode main calls — the memory writer)
and ``main`` (everything else). A turn may also be a callable ``(messages, tools) -> FakeTurn``
for content-dependent replies. Empty queues answer ``{"route": "agent"}``, ``{"facts": []}``
and an echo respectively.
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from santro.api.errors import SantroError
from santro.brain.llm import ChatMessage, Completion, LLMEvent, ModelRole, TextDelta, ToolCall


@dataclass
class FakeTurn:
    text: str = ""
    tool_calls: list[tuple[str, dict[str, Any] | str]] = field(default_factory=list)
    """``(tool name, args)``; args may be a raw string to simulate invalid JSON."""
    delay_s: float = 0.0
    """Sleep before answering (to test timeouts and cancellation)."""
    error: SantroError | None = None


Responder = Callable[[Sequence[ChatMessage], Sequence[Mapping[str, Any]] | None], FakeTurn]
Scripted = FakeTurn | Responder


Queue = Literal["main", "router", "memory"]


def queue_for(role: ModelRole, json_mode: bool) -> Queue:
    if role == "router":
        return "router"
    return "memory" if json_mode else "main"


@dataclass
class FakeCall:
    queue: Queue
    role: ModelRole
    messages: list[ChatMessage]
    tool_names: list[str]
    json_mode: bool


class FakeLLM:
    def __init__(self, *, token_delay_s: float = 0.0) -> None:
        self.token_delay_s = token_delay_s
        self._queues: dict[Queue, deque[Scripted]] = {
            "main": deque(),
            "router": deque(),
            "memory": deque(),
        }
        self.calls: list[FakeCall] = []

    def push(self, *turns: Scripted, role: Queue = "main") -> FakeLLM:
        self._queues[role].extend(turns)
        return self

    def calls_for(self, queue: Queue) -> list[FakeCall]:
        return [c for c in self.calls if c.queue == queue]

    def _next(
        self,
        queue_name: Queue,
        messages: Sequence[ChatMessage],
        tools: Sequence[Mapping[str, Any]] | None,
    ) -> FakeTurn:
        queue = self._queues[queue_name]
        if queue:
            item = queue.popleft()
            return item if isinstance(item, FakeTurn) else item(messages, tools)
        if queue_name == "router":
            return FakeTurn(text='{"route": "agent"}')
        if queue_name == "memory":
            return FakeTurn(text='{"facts": []}')
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        return FakeTurn(text=f"You said: {last_user}")

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        role: ModelRole,
        tools: Sequence[Mapping[str, Any]] | None,
        json_mode: bool,
        model: str,
    ) -> AsyncIterator[LLMEvent]:
        queue = queue_for(role, json_mode)
        self.calls.append(
            FakeCall(
                queue=queue,
                role=role,
                messages=[dict(m) for m in messages],
                tool_names=[str(t.get("function", {}).get("name")) for t in tools or []],
                json_mode=json_mode,
            )
        )
        turn = self._next(queue, messages, tools)
        if turn.delay_s:
            await asyncio.sleep(turn.delay_s)
        if turn.error is not None:
            raise turn.error
        words = turn.text.split(" ") if turn.text else []
        for i, word in enumerate(words):
            yield TextDelta(word if i == len(words) - 1 else word + " ")
            if self.token_delay_s:
                await asyncio.sleep(self.token_delay_s)
            else:
                await asyncio.sleep(0)
        calls = [
            ToolCall(
                id=f"call_{len(self.calls)}_{i}",
                name=name,
                arguments=args if isinstance(args, str) else json.dumps(args),
            )
            for i, (name, args) in enumerate(turn.tool_calls)
        ]
        prompt_tokens = sum(len(str(m.get("content", ""))) // 4 for m in messages)
        yield Completion(
            content=turn.text,
            tool_calls=calls,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=max(1, len(words)),
            finish_reason="tool_calls" if calls else "stop",
        )
