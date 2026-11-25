"""Loading, layering and persisting :class:`~santro.api.schemas.Settings`.

Effective settings are built from four layers, later layers winning key by key:

1. Static defaults declared on the contract models.
2. Profile defaults: ``profile`` from ``benchmark.json`` (unless set), ``models`` from §10.
3. The user layer: ``SANTRO_HOME/santro.toml``. ``PATCH /settings`` writes here.
4. Environment overrides: ``SANTRO__<SECTION>__<KEY>=<value>`` (value parsed as JSON if possible),
   e.g. ``SANTRO__USER__NAME=Santheesh`` or ``SANTRO__VOICE__ENABLED=false``. Never persisted.

Process-level options (home, log level) come from :class:`CoreEnv`.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import structlog
import tomli_w
from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from santro.api.schemas import Profile, Settings, SettingsPatch
from santro.config.paths import SantroPaths
from santro.config.profiles import (
    PROFILE_MODELS,
    ProfileSource,
    load_benchmark,
    resolve_profile,
)

log = structlog.get_logger(__name__)

ENV_OVERRIDE_PREFIX = "SANTRO__"

type JsonDict = dict[str, Any]


class SettingsError(Exception):
    """``santro.toml`` is unreadable or invalid. The message is safe to show the user."""


class CoreEnv(BaseSettings):
    """Process options read from ``SANTRO_*`` environment variables."""

    model_config = SettingsConfigDict(env_prefix="SANTRO_", extra="ignore")

    home: Path | None = None
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    log_console: bool = True
    """Also log human-readable lines to stderr (JSON always goes to ``logs/``)."""
    llm_provider: Literal["ollama", "fake"] = "ollama"
    """``fake`` runs the scripted offline model (tests, ``--fake`` evals, demos)."""
    fake_script: Path | None = None
    """With ``llm_provider=fake``: a JSON script of canned answers (``santro.brain.fake_llm``)."""
    ollama_url: str = "http://127.0.0.1:11434"
    voice_autostart: bool = True
    proactive: bool = True
    """Run the scheduler (watchers, timed briefs). Briefs on demand work either way."""
    """Start the voice process at startup when ``[voice] enabled`` (tests turn this off)."""
    tool_servers: str | None = None
    """Comma-separated tool servers to run (e.g. ``fs,shell``); unset = all, empty = none."""


# ----------------------------------------------------------------------------- dict helpers


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> JsonDict:
    """Recursively merge ``override`` into a copy of ``base``; non-dict values replace."""
    merged: JsonDict = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def _drop_none(data: Mapping[str, Any]) -> JsonDict:
    """Drop ``None`` values: TOML has no null; ``None`` is every nullable field's default."""
    cleaned: JsonDict = {}
    for key, value in data.items():
        if value is None:
            continue
        if isinstance(value, Mapping):
            nested = _drop_none(value)
            if nested:
                cleaned[key] = nested
        else:
            cleaned[key] = value
    return cleaned


def _parse_env_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def env_overrides(environ: Mapping[str, str]) -> JsonDict:
    """Collect ``SANTRO__A__B=value`` variables into ``{"a": {"b": value}}``."""
    result: JsonDict = {}
    for name, raw in environ.items():
        if not name.startswith(ENV_OVERRIDE_PREFIX):
            continue
        parts = [p.lower() for p in name[len(ENV_OVERRIDE_PREFIX) :].split("__") if p]
        if not parts:
            continue
        node = result
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                break
            node = child
        else:
            node[parts[-1]] = _parse_env_value(raw)
    return result


# ----------------------------------------------------------------------------- store


class SettingsStore:
    """Owns the user layer on disk and the current effective :class:`Settings`."""

    def __init__(self, paths: SantroPaths, environ: Mapping[str, str] | None = None) -> None:
        self._paths = paths
        self._environ: Mapping[str, str] = os.environ if environ is None else environ
        self._user: JsonDict = {}
        self._settings: Settings | None = None
        self._profile_source: ProfileSource = "fallback"

    @property
    def path(self) -> Path:
        return self._paths.config_file

    @property
    def settings(self) -> Settings:
        if self._settings is None:
            return self.load()
        return self._settings

    @property
    def profile_source(self) -> ProfileSource:
        return self._profile_source

    def load(self) -> Settings:
        """(Re)read ``santro.toml`` and ``benchmark.json`` and rebuild the effective settings."""
        self._user = self._read_user_layer()
        try:
            self._settings = self._build(self._user)
        except ValidationError as exc:
            raise SettingsError(_describe(exc, self.path)) from exc
        log.info(
            "settings.loaded",
            profile=self._settings.profile,
            profile_source=self._profile_source,
            config=str(self.path),
        )
        return self._settings

    def apply_patch(self, patch: SettingsPatch) -> Settings:
        """Merge a deep-partial patch into the user layer, validate, persist and return the result.

        Raises :class:`pydantic.ValidationError` if the merged settings are invalid; nothing is
        written in that case.
        """
        changes = patch.model_dump(exclude_unset=True)
        user = _drop_none(deep_merge(self._user, changes))
        settings = self._build(user)
        self._write_user_layer(user)
        self._user = user
        self._settings = settings
        log.info("settings.patched", keys=sorted(changes))
        return settings

    # -- internals ---------------------------------------------------------------------

    def _read_user_layer(self) -> JsonDict:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        try:
            return tomllib.loads(raw.decode("utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise SettingsError(f"{self.path} is not valid TOML: {exc}") from exc

    def _write_user_layer(self, user: JsonDict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(tomli_w.dumps(user), encoding="utf-8")
        tmp.replace(self.path)

    def _build(self, user: JsonDict) -> Settings:
        layered = deep_merge(user, env_overrides(self._environ))
        explicit = layered.get("profile")
        explicit_profile: Profile | None = explicit if explicit in PROFILE_MODELS else None
        benchmark = None if explicit_profile else load_benchmark(self._paths.benchmark)
        profile, source = resolve_profile(explicit_profile, benchmark)
        self._profile_source = source
        base: JsonDict = {
            "profile": profile,
            "models": PROFILE_MODELS[profile].model_dump(),
        }
        return Settings.model_validate(deep_merge(base, layered))


def _describe(exc: ValidationError, path: Path) -> str:
    problems = "; ".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
    )
    return f"Invalid settings in {path} (or SANTRO__* env vars): {problems}"
