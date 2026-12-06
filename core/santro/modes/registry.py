"""Built-in presets plus the user's ``SANTRO_HOME/modes/*.toml`` (overrides and custom modes).

A user file with a built-in id overrides only the fields it sets; a new id is a custom mode. Each
mode is resolved against the current settings: the engine follows ``models.tts``, Normal speaks
with ``models.tts_voice``, and a voice that isn't downloaded falls back to the Normal voice with
a warning. A mode that lists ``engines`` without the one in use is unavailable.
"""

from __future__ import annotations

import threading
import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import structlog
import tomli_w
from pydantic import ValidationError

from santro.api.schemas import ModeTts, Settings, VoiceModeInfo
from santro.api.schemas.requests import ModePatch
from santro.config.settings import deep_merge
from santro.modes.models import BlendPart, Engine, VoiceMode
from voice import voices as catalog

log = structlog.get_logger(__name__)

BUILTIN_IDS: tuple[str, ...] = ("normal", "monster", "light", "work")
"""Display and cycle order."""
DEFAULT_MODE = "normal"

JsonDict = dict[str, Any]


def _builtin_raw() -> dict[str, JsonDict]:
    folder = resources.files("santro.modes").joinpath("presets")
    raw: dict[str, JsonDict] = {}
    for mode_id in BUILTIN_IDS:
        raw[mode_id] = tomllib.loads(folder.joinpath(f"{mode_id}.toml").read_text("utf-8"))
    return raw


@dataclass(frozen=True, slots=True)
class ResolvedVoice:
    """What the voice process speaks with for a mode, on the engine in use."""

    engine: Engine
    voice: str
    """A voice id, or ``a+b`` for a Kokoro blend."""
    blend: tuple[BlendPart, ...]
    speed: float
    warnings: tuple[str, ...]


class ModeRegistry:
    def __init__(self, user_dir: Path, voice_models: Path) -> None:
        self.user_dir = user_dir
        self.voice_models = voice_models
        self._lock = threading.Lock()
        self._builtin = _builtin_raw()
        self._modes: dict[str, VoiceMode] = {}
        self._overridden: set[str] = set()
        self.problems: dict[str, str] = {}
        """User files that were skipped, by file name, with the reason."""
        self.reload()

    # -- loading -----------------------------------------------------------------------

    def reload(self) -> None:
        modes = {mode_id: VoiceMode.model_validate(raw) for mode_id, raw in self._builtin.items()}
        overridden: set[str] = set()
        problems: dict[str, str] = {}
        for path in sorted(self.user_dir.glob("*.toml")) if self.user_dir.is_dir() else []:
            try:
                raw = tomllib.loads(path.read_text("utf-8"))
                mode_id = str(raw.get("id") or path.stem)
                raw["id"] = mode_id
                merged = deep_merge(self._builtin.get(mode_id, {}), raw)
                modes[mode_id] = VoiceMode.model_validate(merged)
                if mode_id in self._builtin:
                    overridden.add(mode_id)
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValidationError) as exc:
                problems[path.name] = str(exc).splitlines()[0][:200]
                log.warning("modes.file_skipped", file=path.name, error=problems[path.name])
        with self._lock:
            self._modes, self._overridden, self.problems = modes, overridden, problems

    # -- lookups -----------------------------------------------------------------------

    def ids(self) -> list[str]:
        with self._lock:
            custom = sorted(m for m in self._modes if m not in BUILTIN_IDS)
        return [*BUILTIN_IDS, *custom]

    def get(self, mode_id: str) -> VoiceMode | None:
        with self._lock:
            return self._modes.get(mode_id)

    def require(self, mode_id: str) -> VoiceMode:
        """The mode, or Normal when ``mode_id`` is unknown (e.g. a deleted custom mode)."""
        return self.get(mode_id) or self._modes[DEFAULT_MODE]

    def is_builtin(self, mode_id: str) -> bool:
        return mode_id in self._builtin

    def is_overridden(self, mode_id: str) -> bool:
        with self._lock:
            return mode_id in self._overridden

    # -- resolution --------------------------------------------------------------------

    def available(self, mode: VoiceMode, settings: Settings) -> bool:
        return catalog.engine_of(settings.models.tts) in mode.engines

    def installed(self, voice: str, engine: Engine, settings: Settings) -> bool:
        """Whether ``voice`` is downloaded (the mock server says yes to everything)."""
        return catalog.installed(voice, engine, self.voice_models, settings.profile)

    def resolve_voice(self, mode: VoiceMode, settings: Settings) -> ResolvedVoice:
        engine = catalog.engine_of(settings.models.tts)
        normal = settings.models.tts_voice
        warnings: list[str] = []
        blend: tuple[BlendPart, ...] = ()
        if mode.id == DEFAULT_MODE:
            voice = normal
        elif engine == "kokoro" and mode.tts.kokoro_blend:
            blend = tuple(mode.tts.kokoro_blend)
            voice = "+".join(part.voice for part in blend)
        elif engine == "kokoro":
            voice = mode.tts.kokoro_voice or normal
        else:
            voice = mode.tts.piper_model or normal
        installed = self.installed(blend[0].voice if blend else voice, engine, settings)
        if not installed and voice != normal:
            warnings.append(
                f"The {mode.name} voice ({voice}) isn't downloaded, so it uses your Normal voice. "
                "Run `uv run --extra voice python -m voice setup` to fetch it."
            )
            voice, blend = normal, ()
        elif not installed:
            warnings.append(
                "Voice models aren't downloaded yet: run `uv run --extra voice python -m voice "
                "setup`. Wording still changes with the mode."
            )
        if engine not in mode.engines:
            warnings.append(f"{mode.name} only works with {' or '.join(mode.engines)} voices.")
        return ResolvedVoice(engine, voice, blend, mode.tts.speed, tuple(warnings))

    def info(self, mode_id: str, settings: Settings) -> VoiceModeInfo:
        mode = self.require(mode_id)
        voice = self.resolve_voice(mode, settings)
        return VoiceModeInfo(
            id=mode.id,
            name=mode.name,
            tagline=mode.tagline,
            builtin=self.is_builtin(mode.id),
            overridden=self.is_overridden(mode.id),
            tts=ModeTts(engine=voice.engine, voice=voice.voice, speed=voice.speed),
            fx=mode.fx,
            ui=mode.ui,
            available=self.available(mode, settings),
            warnings=list(voice.warnings),
        )

    # -- user overrides ----------------------------------------------------------------

    def _path(self, mode_id: str) -> Path:
        return self.user_dir / f"{mode_id}.toml"

    def _read_user(self, mode_id: str) -> JsonDict:
        try:
            return tomllib.loads(self._path(mode_id).read_text("utf-8"))
        except FileNotFoundError:
            return {}

    def save_override(self, mode_id: str, patch: ModePatch, engine: Engine) -> VoiceMode:
        """Merge ``patch`` into the user file for ``mode_id`` (validated before writing).

        ``tts.voice`` is stored for ``engine``; on Kokoro it replaces any blend.
        """
        current = self.get(mode_id)
        if current is None:
            raise KeyError(mode_id)
        changes = patch.model_dump(exclude_unset=True, exclude_none=True)
        tts = changes.pop("tts", {})
        user = self._read_user(mode_id)
        if "voice" in tts:
            if engine == "kokoro":
                user.setdefault("tts", {})["kokoro_voice"] = tts["voice"]
                user["tts"]["kokoro_blend"] = []  # a chosen voice replaces the preset's blend
            else:
                user.setdefault("tts", {})["piper_model"] = tts["voice"]
        if "speed" in tts:
            user.setdefault("tts", {})["speed"] = tts["speed"]
        user = deep_merge(user, changes)
        user["id"] = mode_id
        merged = deep_merge(current.model_dump(mode="json", exclude_none=True), user)
        mode = VoiceMode.model_validate(merged)  # raises before anything is written
        self.user_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path(mode_id).with_suffix(".toml.tmp")
        tmp.write_text(tomli_w.dumps(user), encoding="utf-8")
        tmp.replace(self._path(mode_id))
        self.reload()
        return mode

    def reset(self, mode_id: str) -> None:
        """Remove the user override of a built-in mode."""
        self._path(mode_id).unlink(missing_ok=True)
        self.reload()
