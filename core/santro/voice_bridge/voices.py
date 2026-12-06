"""``GET /voice/voices`` and "use a female voice": the catalog in :mod:`voice.voices`, for the
engine in ``models.tts``, with what is downloaded and what is in use."""

from __future__ import annotations

from santro.api.schemas import Settings, SettingsPatch, VoiceOption
from santro.api.schemas.requests import ModelSettingsPatch
from santro.bus import EventBus
from santro.config import SettingsStore
from santro.config.paths import SantroPaths
from santro.settings_updates import apply_settings_patch
from voice import voices as catalog


def voice_options(settings: Settings, paths: SantroPaths) -> list[VoiceOption]:
    engine = catalog.engine_of(settings.models.tts)
    current = settings.models.tts_voice
    options = [
        VoiceOption(
            id=voice.id,
            name=voice.name,
            gender=voice.gender,
            accent=voice.accent,
            engine=engine,
            installed=catalog.installed(voice.id, engine, paths.voice_models, settings.profile),
            current=voice.id == current,
        )
        for voice in catalog.voices_for(engine)
    ]
    if not any(option.current for option in options):  # a voice set by hand in santro.toml
        options.insert(
            0,
            VoiceOption(
                id=current,
                name=current,
                gender=None,
                accent=None,
                engine=engine,
                installed=catalog.installed(current, engine, paths.voice_models, settings.profile),
                current=True,
            ),
        )
    return options


class VoiceSwitcher:
    """ "Use a female voice", "switch to a male voice", "change your voice" (fast path)."""

    def __init__(self, store: SettingsStore, bus: EventBus, paths: SantroPaths) -> None:
        self._store = store
        self._bus = bus
        self._paths = paths

    async def switch(self, gender: catalog.Gender | None) -> str:
        """Change ``models.tts_voice`` and say what happened (the reply Santro speaks)."""
        settings = self._store.settings
        engine = catalog.engine_of(settings.models.tts)
        current = settings.models.tts_voice
        known = catalog.find(current)
        if gender is None:  # "change your voice": the other gender
            gender = "male" if known is not None and known.gender == "female" else "female"
        target = catalog.gender_voice(engine, gender, current)
        voice = catalog.find(target)
        name = voice.name if voice is not None else target
        if target == current:
            return f"I'm already speaking as {name}, a {gender} voice."
        if not catalog.installed(target, engine, self._paths.voice_models, settings.profile):
            return (
                f"{name}'s voice isn't downloaded yet. Run `uv run python -m voice setup` once, "
                "then ask me again."
            )
        patch = SettingsPatch(models=ModelSettingsPatch(tts_voice=target))
        await apply_settings_patch(self._store, self._bus, patch)
        return f"Okay, I'll speak as {name} now, a {gender} voice."
