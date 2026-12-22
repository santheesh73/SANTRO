"""LiteLLM's real Ollama code path against a protocol-accurate fake Ollama server."""

from __future__ import annotations

import json
import socket
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from santro.api.errors import SantroError
from santro.api.schemas import Settings
from santro.brain.llm import (
    CONTEXT_WINDOW,
    SMALL_CONTEXT_WINDOW,
    Completion,
    LLMClient,
    TextDelta,
)
from santro.config.profiles import PROFILE_MODELS
from tests.contract.harness import LiveServer, serve


def fake_ollama(received: list[dict[str, Any]]) -> FastAPI:
    app = FastAPI()

    @app.post("/api/chat")
    async def chat(request: Request) -> Any:
        body = await request.json()
        received.append(body)
        if body["model"] == "missing:1b":
            return JSONResponse({"error": "model 'missing:1b' not found"}, status_code=404)
        last = body["messages"][-1]["content"]

        async def lines() -> AsyncIterator[bytes]:
            def line(obj: dict[str, Any]) -> bytes:
                return (json.dumps(obj) + "\n").encode()

            base = {"model": body["model"], "created_at": "2026-11-22T13:20:05Z"}
            if body.get("tools") and "tool" in last:
                yield line(
                    {
                        **base,
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"function": {"name": "echo__say", "arguments": {"text": "hi"}}}
                            ],
                        },
                        "done": False,
                    }
                )
            else:
                for word in ["Hello", " from", " Ollama."]:
                    yield line(
                        {**base, "message": {"role": "assistant", "content": word}, "done": False}
                    )
            yield line(
                {
                    **base,
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 42,
                    "eval_count": 3,
                }
            )

        return StreamingResponse(lines(), media_type="application/x-ndjson")

    @app.get("/api/ps")
    async def ps() -> dict[str, Any]:
        return {"models": [{"name": "qwen3:4b"}]}

    return app


@pytest.fixture
def ollama() -> Iterator[tuple[LiveServer, list[dict[str, Any]]]]:
    received: list[dict[str, Any]] = []
    with serve(fake_ollama(received)) as live:
        yield live, received


@pytest.fixture
def no_other_hosts(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Fail if anything but loopback is contacted (privacy)."""
    attempts: list[Any] = []
    real = socket.getaddrinfo

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in ("127.0.0.1", "localhost", "::1"):
            attempts.append(host)
            raise OSError(f"blocked non-local host {host}")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded)
    return attempts


def client(url: str, model: str = "qwen3:4b") -> LLMClient:
    settings = Settings.model_validate(
        {"profile": "lite", "models": {**PROFILE_MODELS["lite"].model_dump(), "main": model}}
    )
    return LLMClient(settings=lambda: settings, provider="ollama", ollama_url=url)


async def test_stream_text_with_think_disabled(
    ollama: tuple[LiveServer, list[dict[str, Any]]], no_other_hosts: list[Any]
) -> None:
    live, received = ollama
    llm = client(f"http://127.0.0.1:{live.port}")
    events = [e async for e in llm.stream([{"role": "user", "content": "hi"}])]
    deltas = [e.text for e in events if isinstance(e, TextDelta)]
    final = events[-1]
    assert isinstance(final, Completion)
    assert "".join(deltas) == "Hello from Ollama." == final.content
    assert final.prompt_tokens == 42 and final.completion_tokens == 3
    assert received[0]["model"] == "qwen3:4b"
    assert received[0]["think"] is False, "qwen3 thinking must be off for latency"
    assert received[0]["stream"] is True
    assert received[0]["options"]["num_ctx"] == CONTEXT_WINDOW, "or Ollama picks, and cuts, for us"
    assert no_other_hosts == []


async def test_the_window_is_fixed_per_model() -> None:
    settings = Settings.model_validate(
        {"profile": "balanced", "models": PROFILE_MODELS["balanced"].model_dump()}
    )
    llm = LLMClient(settings=lambda: settings, provider="ollama")
    assert llm.target("main").num_ctx == CONTEXT_WINDOW
    assert llm.target("router").num_ctx == SMALL_CONTEXT_WINDOW
    same = settings.models.model_copy(update={"router": settings.models.main})
    llm = LLMClient(settings=lambda: settings.model_copy(update={"models": same}))
    assert llm.target("router").num_ctx == CONTEXT_WINDOW, "a different value would reload it"


async def test_tool_calls_are_parsed(
    ollama: tuple[LiveServer, list[dict[str, Any]]], no_other_hosts: list[Any]
) -> None:
    live, received = ollama
    llm = client(f"http://127.0.0.1:{live.port}")
    tools = [
        {
            "type": "function",
            "function": {
                "name": "echo__say",
                "description": "Echo.",
                "parameters": {"type": "object", "properties": {"text": {"type": "string"}}},
            },
        }
    ]
    final = await llm.complete([{"role": "user", "content": "use a tool"}], tools=tools)
    assert [(c.name, json.loads(c.arguments)) for c in final.tool_calls] == [
        ("echo__say", {"text": "hi"})
    ]
    assert received[0]["tools"][0]["function"]["name"] == "echo__say"
    assert no_other_hosts == []


async def test_missing_model_and_unreachable_server(
    ollama: tuple[LiveServer, list[dict[str, Any]]], no_other_hosts: list[Any]
) -> None:
    live, _ = ollama
    with pytest.raises(SantroError) as excinfo:
        await client(f"http://127.0.0.1:{live.port}", "missing:1b").complete(
            [{"role": "user", "content": "hi"}]
        )
    assert excinfo.value.code == "unavailable" and "ollama pull missing:1b" in excinfo.value.message
    assert excinfo.value.details == {"reason": "model_missing"}
    with pytest.raises(SantroError) as excinfo:
        await client("http://127.0.0.1:9").complete([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "unavailable"


async def test_probe(ollama: tuple[LiveServer, list[dict[str, Any]]]) -> None:
    live, _ = ollama
    status = await client(f"http://127.0.0.1:{live.port}").probe()
    assert status.reachable and status.models_loaded == ["qwen3:4b"]
    assert not (await client("http://127.0.0.1:9").probe()).reachable


async def test_router_target_and_cloud_rules() -> None:
    llm = client("http://127.0.0.1:9")
    with pytest.raises(SantroError):
        llm.target("router")  # lite profile: rules only
    assert not llm.has_router_model()
    with pytest.raises(SantroError) as excinfo:
        llm.target("cloud")
    assert "disabled" in excinfo.value.message


async def test_core_end_to_end_over_ollama(
    ollama: tuple[LiveServer, list[dict[str, Any]]],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``santro serve`` + POST message → router + main calls through LiteLLM → streamed reply."""
    import httpx

    from santro.app import CoreOptions, create_app
    from tests.contract.harness import ContractClient, assert_run_ordering

    live, received = ollama
    monkeypatch.setenv("SANTRO_OLLAMA_URL", f"http://127.0.0.1:{live.port}")
    (tmp_path / "santro.toml").write_text('profile = "balanced"\n')
    with serve(create_app(CoreOptions(home=tmp_path, configure_logs=False))) as core:
        token = (tmp_path / "auth_token").read_text().strip()
        async with httpx.AsyncClient(
            base_url=core.base_url, headers={"Authorization": f"Bearer {token}"}
        ) as http:
            api = ContractClient(server=core, token=token, http=http)
            await core.app.state.services.llm._litellm()  # warm-up done (slow on Windows)
            health = (await api.get("/health")).json()
            assert health["status"] == "ok" and health["models_loaded"] == ["qwen3:4b"]
            session = await api.new_session()
            async with api.events() as stream:
                accepted = await api.send(session["id"], "tell me something interesting")
                await stream.run_finished(accepted["run_id"], timeout=30)
                events = stream.for_run(accepted["run_id"])
    assert_run_ordering(events)
    done = next(e for e in events if e.type == "assistant.done").data.model_dump()
    assert done["message"]["content"] == "Hello from Ollama."
    assert done["message"]["meta"]["model"] == "qwen3:8b"
    models = [r["model"] for r in received]
    assert "qwen3:8b" in models, "the main model answered"
    if "qwen3:1.7b" in models:  # the router may miss its 1.5 s budget on slow runners (fallback)
        assert models.index("qwen3:1.7b") < models.index("qwen3:8b"), "router classifies first"
