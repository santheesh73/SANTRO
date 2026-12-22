"""LLM layer: one async, streaming interface over LiteLLM (Ollama, Gemini) and a ``fake`` provider.

* Model routing per role: ``main`` / ``router`` → ``settings.models``; ``cloud`` → Gemini.
* Streaming yields :class:`TextDelta` items, then exactly one :class:`Completion`.
* Every call is traced (model, tokens, latency) and errors map to contract error codes.
* qwen3 "thinking" is switched off (``reasoning_effort="none"`` → Ollama ``think: false``), and
  models that think anyway have their reasoning removed (:mod:`santro.brain.reasoning`).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
import structlog

from santro.api.errors import SantroError
from santro.api.schemas import Settings
from santro.brain.reasoning import ReasoningFilter, may_think
from santro.config.profiles import ROUTER_RULES_ONLY
from santro.config.secrets import GEMINI_API_KEY, KeyringSecrets, SecretSource
from santro.observability import TraceRecorder, TraceSpan

if TYPE_CHECKING:
    from santro.brain.fake_llm import FakeLLM

log = structlog.get_logger(__name__)

# Privacy (kickoff §1): LiteLLM must never fetch catalogs or send telemetry on its own.
os.environ.setdefault("LITELLM_OFFLINE_MODE", "true")
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


def unreachable(api_base: str | None) -> str:
    """What to tell the user when the model server can't be reached."""
    if not api_base:
        return "I can't reach the cloud model right now."
    return (
        f"My AI model isn't running (Ollama at {api_base}). Start Ollama and pull your model "
        "(e.g. `ollama pull qwen3:4b-instruct`). Quick commands like “what time is it” or “add "
        "milk to my todos” still work."
    )


def unreachable_error(api_base: str | None) -> SantroError:
    reason = "model_server_down" if api_base else "cloud"
    return SantroError("unavailable", unreachable(api_base), details={"reason": reason})


def ensure_loopback_bypasses_proxy() -> None:
    """Make every HTTP client (LiteLLM's httpx included) talk to Ollama directly.

    On Windows, Python also reads the *registry* system proxy, and httpx would send
    ``127.0.0.1`` through it. Registry proxies are copied into the environment (so cloud calls
    keep using them) and loopback is added to ``NO_PROXY``.
    """
    import urllib.request

    proxies = urllib.request.getproxies()
    env_has_proxy = any(
        os.environ.get(name)
        for name in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
        )
    )
    if not env_has_proxy:
        for scheme in ("http", "https"):
            if proxies.get(scheme):
                os.environ[f"{scheme.upper()}_PROXY"] = proxies[scheme]
    existing = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or proxies.get("no", "")
    entries = [e.strip() for e in existing.split(",") if e.strip()]
    for host in LOOPBACK_HOSTS:
        if host not in entries:
            entries.append(host)
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = ",".join(entries)


ensure_loopback_bypasses_proxy()

ModelRole = Literal["main", "router", "cloud"]
Provider = Literal["ollama", "fake"]

GEMINI_KEY_NAME = GEMINI_API_KEY
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_TIMEOUT_S: dict[ModelRole, float] = {"main": 120.0, "router": 1.5, "cloud": 120.0}
PROBE_TTL_S = 10.0
CONTEXT_WINDOW = 8192
"""``num_ctx`` for the main model. Without it Ollama picks a window from the free VRAM (4,096 on
most PCs) and silently cuts longer prompts from the front, system prompt first. One value per
model, always: Ollama reloads a model whose window changes between calls."""
SMALL_CONTEXT_WINDOW = 4096
"""``num_ctx`` for a separate router model: short prompts, less VRAM."""

ChatMessage = dict[str, Any]
"""OpenAI-style chat message (``role``, ``content``, ``tool_calls``, ``tool_call_id``)."""


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str
    """Raw JSON text, exactly as the model produced it (validated later)."""

    def to_message_part(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class Completion:
    content: str
    tool_calls: list[ToolCall]
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None


LLMEvent = TextDelta | Completion


@dataclass(frozen=True, slots=True)
class ModelTarget:
    model: str
    """Model name as the user configured it (``qwen3:8b``)."""
    litellm_model: str
    """LiteLLM model string (``ollama_chat/qwen3:8b``)."""
    api_base: str | None = None
    api_key: str | None = None
    num_ctx: int | None = None
    """Context window to ask Ollama for."""


@dataclass
class LLMStatus:
    reachable: bool
    models_loaded: list[str] = field(default_factory=list)
    checked_at: float = 0.0


class LLMClient:
    def __init__(
        self,
        *,
        settings: Any,
        traces: TraceRecorder | None = None,
        provider: Provider = "ollama",
        ollama_url: str = "http://127.0.0.1:11434",
        fake: FakeLLM | None = None,
        secrets: SecretSource | None = None,
    ) -> None:
        self._settings_provider = settings
        self._traces = traces
        self.provider: Provider = provider
        self.ollama_url = ollama_url.rstrip("/")
        self.fake = fake
        self._secrets = secrets or KeyringSecrets()
        self._status = LLMStatus(reachable=False)
        self._litellm_task: asyncio.Future[Any] | None = None
        self._thinks: dict[str, bool] = {}
        """Per model: does it reason before answering even with thinking off? (learned)"""
        if provider == "fake" and fake is None:
            from santro.brain.fake_llm import FakeLLM

            self.fake = FakeLLM()

    @property
    def settings(self) -> Settings:
        value = self._settings_provider()
        assert isinstance(value, Settings)
        return value

    # ------------------------------------------------------------------ routing

    def has_router_model(self) -> bool:
        return self.provider == "fake" or self.settings.models.router != ROUTER_RULES_ONLY

    def target(self, role: ModelRole) -> ModelTarget:
        settings = self.settings
        if role == "cloud":
            if not settings.cloud.enabled or settings.cloud.provider != "gemini":
                raise SantroError("unavailable", "Cloud models are disabled in settings")
            key = self._secrets.get(GEMINI_KEY_NAME)
            if not key:
                raise SantroError(
                    "unavailable",
                    "No Gemini API key in the keyring (service 'santro', name 'gemini_api_key')",
                )
            model = settings.cloud.model or DEFAULT_GEMINI_MODEL
            return ModelTarget(model=model, litellm_model=f"gemini/{model}", api_key=key)
        model = settings.models.main if role == "main" else settings.models.router
        if role == "router" and model == ROUTER_RULES_ONLY:
            raise SantroError("unavailable", "This profile has no router model")
        return ModelTarget(
            model=model,
            litellm_model=f"ollama_chat/{model}",
            api_base=self.ollama_url,
            num_ctx=CONTEXT_WINDOW if model == settings.models.main else SMALL_CONTEXT_WINDOW,
        )

    # ------------------------------------------------------------------ calls

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        role: ModelRole = "main",
        tools: Sequence[Mapping[str, Any]] | None = None,
        json_mode: bool = False,
        timeout_s: float | None = None,
        run_id: str | None = None,
        session_id: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[LLMEvent]:
        """Stream a chat completion. The last item is always a :class:`Completion`."""
        timeout = timeout_s if timeout_s is not None else DEFAULT_TIMEOUT_S[role]
        target = self._fake_target(role) if self.provider == "fake" else self.target(role)
        if target.api_base and not (await self.probe()).reachable:
            # Fail fast: a refused connection can take seconds per attempt (Windows).
            raise unreachable_error(target.api_base)
        async with self._span(role, target, run_id, session_id) as span:
            try:
                async with asyncio.timeout(timeout):
                    if self.provider == "fake":
                        assert self.fake is not None
                        source = self.fake.stream(
                            messages,
                            role=role,
                            tools=tools,
                            json_mode=json_mode,
                            model=target.model,
                        )
                    else:
                        source = self._litellm_stream(
                            target, messages, tools, json_mode, temperature, max_tokens
                        )
                    async for event in self._without_reasoning(target.model, source):
                        if isinstance(event, Completion):
                            span.prompt_tokens = event.prompt_tokens
                            span.completion_tokens = event.completion_tokens
                        yield event
            except TimeoutError as exc:
                span.error_code = "timeout"
                raise SantroError(
                    "timeout", f"The model {target.model} did not answer within {timeout:g} s"
                ) from exc
            except SantroError as exc:
                span.error_code = exc.code
                raise

    async def _without_reasoning(
        self, model: str, source: AsyncIterator[LLMEvent]
    ) -> AsyncIterator[LLMEvent]:
        """``source`` with any reasoning before ``</think>`` removed from the text and the
        completion. Text is held back only for models that think, or that might and are new."""
        reasoning = ReasoningFilter(hold=self._thinks.get(model, may_think(model)))
        shown: list[str] = []
        async for event in source:
            if isinstance(event, TextDelta):
                text = reasoning.feed(event.text)
                if text:
                    shown.append(text)
                    yield TextDelta(text)
                continue
            rest = reasoning.finish()
            if rest:
                shown.append(rest)
                yield TextDelta(rest)
            if reasoning.saw_reasoning and not self._thinks.get(model, False):
                log.warning(
                    "llm.model_thinks",
                    model=model,
                    advice="this model reasons before every answer, which is slow; use an "
                    "instruct (non-thinking) model, e.g. qwen3:4b-instruct",
                )
            self._thinks[model] = reasoning.saw_reasoning
            yield replace(event, content="".join(shown)) if reasoning.saw_reasoning else event

    def _span(
        self, role: ModelRole, target: ModelTarget, run_id: str | None, session_id: str | None
    ) -> AbstractAsyncContextManager[TraceSpan]:
        if self._traces is None:
            return _null_span(role)
        return self._traces.span(
            "llm", role, run_id=run_id, session_id=session_id, model=target.model
        )

    async def complete(self, messages: Sequence[ChatMessage], **kwargs: Any) -> Completion:
        """Non-streaming convenience wrapper around :meth:`stream`."""
        final: Completion | None = None
        async for event in self.stream(messages, **kwargs):
            if isinstance(event, Completion):
                final = event
        assert final is not None
        return final

    def _fake_target(self, role: ModelRole) -> ModelTarget:
        name = "fake-router" if role == "router" else "fake"
        return ModelTarget(model=name, litellm_model=name)

    async def _litellm_stream(
        self,
        target: ModelTarget,
        messages: Sequence[ChatMessage],
        tools: Sequence[Mapping[str, Any]] | None,
        json_mode: bool,
        temperature: float | None,
        max_tokens: int | None,
    ) -> AsyncIterator[LLMEvent]:
        litellm = await self._litellm()
        kwargs: dict[str, Any] = {
            "model": target.litellm_model,
            "messages": list(messages),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if target.api_base:
            kwargs["api_base"] = target.api_base
            kwargs["reasoning_effort"] = "none"  # qwen3: no <think> phase (latency)
        if target.num_ctx:
            kwargs["num_ctx"] = target.num_ctx
        if target.api_key:
            kwargs["api_key"] = target.api_key
        if tools:
            kwargs["tools"] = list(tools)
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if temperature is not None:
            kwargs["temperature"] = temperature
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        accumulator = _ToolCallAccumulator()
        content: list[str] = []
        usage: tuple[int | None, int | None] = (None, None)
        finish_reason: str | None = None
        try:
            response = await litellm.acompletion(**kwargs)
            async for chunk in response:
                usage = _usage(chunk) or usage
                for choice in getattr(chunk, "choices", None) or []:
                    delta = getattr(choice, "delta", None)
                    if getattr(choice, "finish_reason", None):
                        finish_reason = choice.finish_reason
                    if delta is None:
                        continue
                    text = getattr(delta, "content", None)
                    if text:
                        content.append(text)
                        yield TextDelta(text)
                    for call in getattr(delta, "tool_calls", None) or []:
                        accumulator.add(call)
        except SantroError:
            raise
        except (asyncio.CancelledError, TimeoutError):
            raise
        except Exception as exc:
            raise _map_litellm_error(exc, target) from exc
        yield Completion(
            content="".join(content),
            tool_calls=accumulator.calls(),
            model=target.model,
            prompt_tokens=usage[0],
            completion_tokens=usage[1],
            finish_reason=finish_reason,
        )

    # ------------------------------------------------------------------ warm-up

    def start_warm_up(self) -> None:
        """Import LiteLLM (~4 s) in a worker thread so the first message doesn't pay for it and
        the event loop never blocks on the import."""
        if self.provider != "fake" and self._litellm_task is None:
            self._litellm_task = asyncio.ensure_future(asyncio.to_thread(_import_litellm))

    async def _litellm(self) -> Any:
        self.start_warm_up()
        assert self._litellm_task is not None
        return await asyncio.shield(self._litellm_task)

    # ------------------------------------------------------------------ health

    async def probe(self, *, force: bool = False) -> LLMStatus:
        """Is Ollama reachable, and which models are loaded? Cached for 10 s."""
        now = time.monotonic()
        if not force and now - self._status.checked_at < PROBE_TTL_S:
            return self._status
        if self.provider == "fake":
            self._status = LLMStatus(reachable=True, models_loaded=["fake"], checked_at=now)
            return self._status
        try:
            async with httpx.AsyncClient(timeout=0.5, trust_env=False) as http:
                response = await http.get(f"{self.ollama_url}/api/ps")
                response.raise_for_status()
                loaded = [str(m.get("name")) for m in response.json().get("models", [])]
            self._status = LLMStatus(reachable=True, models_loaded=loaded, checked_at=now)
        except (httpx.HTTPError, ValueError):
            self._status = LLMStatus(reachable=False, checked_at=now)
        return self._status


async def ollama_models(url: str, *, timeout_s: float = 2.0) -> list[str]:
    """Names of the models pulled into Ollama at ``url`` (raises ``httpx.HTTPError``)."""
    async with httpx.AsyncClient(timeout=timeout_s, trust_env=False) as http:
        response = await http.get(f"{url.rstrip('/')}/api/tags")
        response.raise_for_status()
        return [str(m.get("name")) for m in response.json().get("models", [])]


def model_pulled(model: str, pulled: list[str]) -> bool:
    """``qwen3:8b`` is pulled if Ollama lists it (a bare name means ``:latest``)."""
    names = set(pulled)
    return model in names or (":" not in model and f"{model}:latest" in names)


BUNDLED_TOKENIZERS: dict[str, tuple[str, str]] = {
    "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken": (
        "cl100k_base.tiktoken",
        # pragma: allowlist nextline secret
        "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    ),
}
"""Tokenizer files Santro ships (``santro/brain/tokenizers``), with tiktoken's expected SHA-256."""


def install_offline_tokenizers() -> None:
    """Serve tiktoken encodings from bundled files; refuse every other download.

    LiteLLM loads ``cl100k_base`` on every call, and tiktoken downloads it from
    ``openaipublic.blob.core.windows.net`` when its cache misses — which always happens on
    Windows, whose LiteLLM wheel doesn't bundle the file. That would be an unannounced network
    call from the user's PC, so the file ships with Santro and downloads are refused.
    """
    import hashlib
    import importlib.util
    from importlib import resources

    import tiktoken.load as tiktoken_load

    if getattr(tiktoken_load.read_file, "_santro_offline", False):
        return
    ours = resources.files("santro.brain").joinpath("tokenizers")
    spec = importlib.util.find_spec("litellm")
    litellm_dirs = [
        Path(loc) / "litellm_core_utils" / "tokenizers"
        for loc in (spec.submodule_search_locations or [] if spec else [])
    ]
    original = tiktoken_load.read_file

    def read_file(blobpath: str) -> bytes:
        if not blobpath.startswith(("http://", "https://")):
            data: bytes = original(blobpath)
            return data
        bundled = BUNDLED_TOKENIZERS.get(blobpath)
        if bundled is not None:
            name, sha256 = bundled
            content = ours.joinpath(name).read_bytes()
            if hashlib.sha256(content).hexdigest() != sha256:
                raise RuntimeError(f"Bundled tokenizer {name} is corrupted")
            return content
        key = hashlib.sha1(blobpath.encode(), usedforsecurity=False).hexdigest()
        for directory in litellm_dirs:
            candidate = directory / key
            if candidate.is_file():
                return candidate.read_bytes()
        raise RuntimeError(f"Santro is offline-only: refusing to download {blobpath}")

    read_file._santro_offline = True  # type: ignore[attr-defined]
    tiktoken_load.read_file = read_file


def _import_litellm() -> Any:
    install_offline_tokenizers()
    import litellm

    litellm.turn_off_message_logging = True
    litellm.suppress_debug_info = True
    # httpx instead of aiohttp: aiohttp's transport fails on Windows' Proactor event loop.
    litellm.disable_aiohttp_transport = True
    # LiteLLM imports providers and loads its tokenizer lazily on the first call, which takes
    # seconds on Windows. Do it here, in the warm-up thread, not during the user's first message.
    import importlib

    for module in (
        "litellm.main",
        "litellm.llms.ollama.chat.transformation",
        "litellm.llms.custom_httpx.http_handler",
    ):
        try:
            importlib.import_module(module)
        except ImportError:
            log.info("llm.warmup_module_missing", module=module)
    try:
        from litellm.main import _get_encoding

        _get_encoding()
    except Exception as exc:  # warm-up is best effort; the real call reports real errors
        log.info("llm.warmup_encoding_failed", error=type(exc).__name__)
    return litellm


@asynccontextmanager
async def _null_span(role: str) -> AsyncIterator[TraceSpan]:
    yield TraceSpan(kind="llm", name=role)


class _ToolCallAccumulator:
    """Merges streamed tool-call fragments (OpenAI style) or whole calls (Ollama style)."""

    def __init__(self) -> None:
        self._calls: dict[int, dict[str, Any]] = {}

    def add(self, call: Any) -> None:
        data = call if isinstance(call, dict) else _as_dict(call)
        index = data.get("index")
        if index is None:
            index = len(self._calls)
        slot = self._calls.setdefault(int(index), {"id": None, "name": "", "arguments": ""})
        if data.get("id"):
            slot["id"] = data["id"]
        function = data.get("function") or {}
        if not isinstance(function, dict):
            function = _as_dict(function)
        if function.get("name"):
            slot["name"] = function["name"]
        arguments = function.get("arguments")
        if isinstance(arguments, dict | list):
            slot["arguments"] = json.dumps(arguments)
        elif isinstance(arguments, str):
            slot["arguments"] += arguments

    def calls(self) -> list[ToolCall]:
        result: list[ToolCall] = []
        for index in sorted(self._calls):
            slot = self._calls[index]
            if not slot["name"]:
                continue
            result.append(
                ToolCall(
                    id=str(slot["id"] or f"call_{index}"),
                    name=str(slot["name"]),
                    arguments=str(slot["arguments"] or "{}"),
                )
            )
        return result


def _as_dict(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "model_dump"):
        dumped: dict[str, Any] = obj.model_dump()
        return dumped
    if hasattr(obj, "__dict__"):
        return dict(vars(obj))
    return {}


def _usage(chunk: Any) -> tuple[int | None, int | None] | None:
    usage = getattr(chunk, "usage", None)
    if not usage:
        return None
    prompt = getattr(usage, "prompt_tokens", None)
    completion = getattr(usage, "completion_tokens", None)
    if prompt is None and completion is None:
        return None
    return prompt, completion


def _map_litellm_error(exc: Exception, target: ModelTarget) -> SantroError:
    name = type(exc).__name__
    text = str(exc)
    lowered = text.lower()
    if "timeout" in name.lower():
        return SantroError("timeout", f"The model {target.model} timed out")
    if "notfound" in name.lower() or ("not found" in lowered and "model" in lowered):
        return SantroError(
            "unavailable",
            f"The model {target.model} is not installed. Run: ollama pull {target.model}",
            details={"reason": "model_missing"},
        )
    if "connection" in name.lower() or "connect" in lowered or "refused" in lowered:
        return unreachable_error(target.api_base)
    if "authentication" in name.lower() or "api key" in lowered:
        return SantroError(
            "unavailable", "The cloud API key was rejected", details={"reason": "cloud"}
        )
    if "ratelimit" in name.lower():
        return SantroError(
            "unavailable",
            "The cloud model is rate-limited; try again shortly",
            details={"reason": "cloud"},
        )
    log.warning("llm.error", error_type=name, error=text[:300])
    return SantroError("internal", f"The model call failed ({name})")
