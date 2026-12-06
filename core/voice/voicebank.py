"""Speaks a sentence in a voice mode: the engine's voice (cached), speed, blend, then effects.

Runs in the pipeline's TTS thread. Kokoro loads once and takes the voice per call; Piper loads one
model per voice (the last three are kept).
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import structlog

from voice.audio import Float32
from voice.earcons import RATE as EARCON_RATE
from voice.earcons import earcon
from voice.fx import FxChain, tts_speed
from voice.ipc import FxConfig, ModeVoice
from voice.tts import Synthesizer, kokoro_lang

log = structlog.get_logger(__name__)

SynthFactory = Callable[[ModeVoice], Synthesizer]
PIPER_CACHE = 3


@dataclass(frozen=True, slots=True)
class Rendered:
    audio: Float32
    rate: int
    tts_ms: int
    fx_ms: int
    key: tuple[object, ...]


class VoiceBank:
    def __init__(self, factory: SynthFactory) -> None:
        self._factory = factory
        self._synths: OrderedDict[tuple[str, str], Synthesizer] = OrderedDict()
        self._chains: dict[tuple[FxConfig, int], FxChain] = {}
        self._styles: dict[tuple[tuple[str, float], ...], Float32] = {}

    def synthesizer(self, mode: ModeVoice) -> Synthesizer:
        # Kokoro: one engine for every voice. Piper: one model per voice.
        ident = (mode.engine, "*" if mode.engine == "kokoro" else mode.voice)
        synth = self._synths.get(ident)
        if synth is None:
            synth = self._factory(mode)
            self._synths[ident] = synth
            while len(self._synths) > PIPER_CACHE + 1:
                self._synths.popitem(last=False)
        self._synths.move_to_end(ident)
        return synth

    def _style(self, synth: Synthesizer, mode: ModeVoice) -> Float32 | None:
        if mode.engine != "kokoro":
            return None
        parts = tuple((b.voice, b.weight) for b in mode.blend) or ((mode.voice, 1.0),)
        if hasattr(synth, "lang"):
            synth.lang = kokoro_lang(parts[0][0])
        style = self._styles.get(parts)
        if style is None:
            blend = getattr(synth, "blend", None)
            if blend is None:  # fakes
                return None
            style = blend(list(parts))
            self._styles[parts] = style
        return style

    def chain(self, fx: FxConfig, rate: int) -> FxChain:
        chain = self._chains.get((fx, rate))
        if chain is None:
            chain = self._chains[(fx, rate)] = FxChain(fx, rate)
        return chain

    def render(self, text: str, mode: ModeVoice, *, clear: bool = False) -> Rendered:
        """Blocking: synthesize ``text`` in ``mode`` and apply its effects (unless ``clear``)."""
        started = time.perf_counter()
        synth = self.synthesizer(mode)
        speed = tts_speed(mode.speed, mode.fx, clear=clear)
        audio = synth.synthesize(text, speed=speed, style=self._style(synth, mode))
        synthesized = time.perf_counter()
        audio = self.chain(mode.fx, synth.sample_rate)(audio, clear=clear)
        done = time.perf_counter()
        return Rendered(
            audio=audio,
            rate=synth.sample_rate,
            tts_ms=round((synthesized - started) * 1000),
            fx_ms=round((done - synthesized) * 1000),
            key=mode.key,
        )

    def earcon(self, mode: ModeVoice) -> Rendered:
        return Rendered(earcon(mode.id), EARCON_RATE, 0, 0, mode.key)

    def preload(self, mode: ModeVoice) -> None:
        """Load the mode's voice now (in the TTS thread) so its first sentence isn't slow."""
        synth = self.synthesizer(mode)
        self._style(synth, mode)
        self.chain(mode.fx, synth.sample_rate)(np.zeros(64, dtype=np.float32))
