"""The voice state machine end to end: real Silero VAD on the fixtures, fake wake word, STT, TTS
and player, and a fake clock that advances 32 ms per frame."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import numpy as np
import pytest

from tests.voice.conftest import fixture
from voice.audio import FRAME_SAMPLES, Int16, frames, read_wav
from voice.ipc import FxConfig, ModeVoice, VoiceConfig
from voice.pipeline import Engines, VoicePipeline
from voice.playback import FakePlayer
from voice.server import FakeWake
from voice.stt import FakeSTT
from voice.tts import FakeTTS
from voice.vad import SileroVAD
from voice.voicebank import VoiceBank

SILENCE = np.zeros(FRAME_SAMPLES * 40, dtype=np.int16)  # 1.28 s


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


class Harness:
    def __init__(
        self, config: VoiceConfig, finals: list[str], player_speed: float, wake_name: str = "fake"
    ) -> None:
        self.clock = Clock()
        self.events: list[Any] = []
        self.stt = FakeSTT(finals, partial="what is")
        self.tts = FakeTTS(ms_per_char=40)
        self.player = FakePlayer(speed=player_speed)
        self.wake = FakeWake(after=3)
        self.wake.name = wake_name
        self.pipe = VoicePipeline(
            config,
            Engines(
                vad=SileroVAD(),
                wake=self.wake,
                stt=self.stt,
                tts=VoiceBank(lambda _mode: self.tts),
                player=self.player,
            ),
            self.events.append,
            clock=self.clock,
        )

    async def feed(self, samples: Int16) -> None:
        for frame in frames(samples):
            self.clock.t += 0.032
            self.pipe.on_frame(frame)
            await asyncio.sleep(0.001)

    def of(self, kind: str) -> list[Any]:
        return [e for e in self.events if e.type == kind]

    def states(self) -> list[str]:
        return [e.state for e in self.of("state")]

    async def until(self, predicate: Callable[[], bool], timeout: float = 5.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        while not predicate():
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(f"timed out; events: {[e.type for e in self.events]}")
            await asyncio.sleep(0.01)


@pytest.fixture
async def make() -> AsyncIterator[Callable[..., Harness]]:
    made: list[Harness] = []

    def factory(
        finals: list[str] | None = None,
        player_speed: float = 20.0,
        wake_name: str = "fake",
        **config: Any,
    ) -> Harness:
        harness = Harness(VoiceConfig(**config), finals or [], player_speed, wake_name)
        made.append(harness)
        return harness

    yield factory
    for harness in made:
        await harness.pipe.aclose()


async def test_wake_listen_final_speak_idle(make: Callable[..., Harness]) -> None:
    h = make(finals=["what is the weather in chennai today"])
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: bool(h.of("final")))
    assert h.of("wake")[0].model == "fake"
    final = h.of("final")[0]
    assert final.text == "what is the weather in chennai today"
    assert 1500 <= final.audio_ms <= 3500, "pre-roll + speech, not the leading silence"
    assert h.of("partial") and h.of("partial")[0].utterance_id == final.utterance_id
    assert h.states() == ["listening", "thinking"]

    h.clock.t += 0.4  # the core's first sentence arrives 400 ms later
    h.pipe.speak("It's sunny in Chennai.", "run_1")
    h.pipe.speak("About 31 degrees.", "run_1", final=True)
    await h.until(lambda: bool(h.of("spoken")))
    assert h.tts.spoken == ["It's sunny in Chennai.", "About 31 degrees."]
    assert h.states() == ["listening", "thinking", "speaking", "idle"]
    assert h.of("spoken")[0].interrupted is False
    (latency,) = h.of("latency")
    assert latency.utterance_id == final.utterance_id
    # core_ms: final → first sentence (≥ the 400 ms we waited, plus trailing frames fed);
    # voice_latency_ms: end of speech → first audio, so it includes core_ms.
    assert latency.core_ms >= 400 and latency.voice_latency_ms >= latency.core_ms
    assert {e.source for e in h.of("level")} == {"mic", "tts"}


MODES = {
    "normal": ModeVoice(id="normal"),
    "monster": ModeVoice(
        id="monster", speed=0.92, fx=FxConfig(pitch_semitones=-3, compressor=True), earcon=True
    ),
    "light": ModeVoice(id="light", speed=1.05, fx=FxConfig(high_shelf_db=2.5), earcon=True),
    "work": ModeVoice(id="work", speed=1.08, fx=FxConfig(compressor=True), earcon=True),
}


@pytest.mark.parametrize("mode_id", list(MODES))
async def test_barge_in_stops_speech_and_listens(
    make: Callable[..., Harness], mode_id: str
) -> None:
    h = make(finals=["first question", "actually stop"], player_speed=1.0)
    h.pipe.set_mode(MODES[mode_id])
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: bool(h.of("final")))
    h.pipe.speak("This is a long answer that keeps going for quite a while.", "run_1")
    await h.until(lambda: h.pipe.state == "speaking")
    await h.feed(read_wav(fixture("other_speech")))  # the user says the wake word over Santro
    await h.until(lambda: len(h.of("final")) == 2)
    (barge,) = h.of("barge_in")
    assert barge.reply_id == "run_1" and barge.reaction_ms <= 128
    assert h.player.stopped_at, "playback was cut"
    spoken = h.of("spoken")
    assert spoken and spoken[0].interrupted is True
    assert h.states()[:4] == ["listening", "thinking", "speaking", "listening"]
    assert h.of("final")[1].text == "actually stop"


async def test_barge_in_can_be_disabled(make: Callable[..., Harness]) -> None:
    h = make(finals=["q"], player_speed=1.0, barge_in=False)
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: bool(h.of("final")))
    h.pipe.speak("A reply that plays for a couple of seconds at least.", "r", final=True)
    await h.until(lambda: h.pipe.state == "speaking")
    await h.feed(read_wav(fixture("other_speech")))
    assert h.of("barge_in") == []


async def start_reply(h: Harness, text: str, **options: Any) -> None:
    before = h.states().count("speaking")
    h.pipe.speak(text, "run_1", final=True, **options)
    # From the events: a short reply can begin and end between two looks at the state.
    await h.until(lambda: h.pipe.state == "speaking" or h.states().count("speaking") > before)


LONG = "This is a long answer about the weather that keeps going for quite a while."


async def test_santros_own_voice_does_not_interrupt_it(make: Callable[..., Harness]) -> None:
    """On open speakers the microphone hears the reply, and the loose wake word may fire on it."""
    h = make(finals=["answer about the weather"] * 50, player_speed=4.0, wake_name="hey_santro")
    await start_reply(h, LONG)
    await h.feed(read_wav(fixture("other_speech"))[: FRAME_SAMPLES * 30])
    await h.until(lambda: bool(h.of("spoken")) and len(h.player.ducks) >= 2)
    assert h.of("wake"), "the wake word did fire"
    assert h.of("barge_in") == [] and h.of("final") == []
    assert h.of("spoken")[0].interrupted is False and not h.player.stopped_at
    assert h.player.ducks[:2] == [True, False], "quieter while it was being checked"
    assert h.states() == ["speaking", "idle"]


async def test_the_wake_phrase_interrupts_and_the_request_follows(
    make: Callable[..., Harness],
) -> None:
    h = make(finals=["keeps going hey santro", "stop"], player_speed=1.0, wake_name="hey_santro")
    await start_reply(h, LONG)
    await h.feed(np.concatenate([read_wav(fixture("other_speech")), SILENCE]))
    await h.until(lambda: bool(h.of("final")))
    (barge,) = h.of("barge_in")
    assert barge.reply_id == "run_1"
    assert [e.text for e in h.of("final")] == ["stop"]
    assert h.player.stopped_at and h.player.ducks == [True, False], "full volume for what follows"
    assert h.states()[:3] == ["speaking", "listening", "thinking"]


async def test_the_echo_of_an_interrupted_reply_is_not_a_request(
    make: Callable[..., Harness],
) -> None:
    h = make(
        finals=["hey santro", "a long answer about the weather", "what time is it"],
        player_speed=1.0,
        wake_name="hey_santro",
    )
    await start_reply(h, LONG)
    speech = np.concatenate([read_wav(fixture("other_speech")), SILENCE])
    await h.feed(np.concatenate([speech, speech]))
    await h.until(lambda: bool(h.of("final")))
    assert [e.text for e in h.of("final")] == ["what time is it"]


async def test_a_reply_that_says_the_name_cannot_interrupt_itself(
    make: Callable[..., Harness],
) -> None:
    h = make(finals=["hey santro"] * 20, player_speed=4.0, wake_name="hey_santro")
    await start_reply(h, "Just say hey Santro and I will listen to whatever you ask me.")
    await h.feed(read_wav(fixture("other_speech"))[: FRAME_SAMPLES * 30])
    await h.until(lambda: bool(h.of("spoken")))
    assert h.of("wake") == [] and h.of("barge_in") == []


async def test_nor_can_its_name_from_the_sentence_before(make: Callable[..., Harness]) -> None:
    h = make(finals=["hey santro"] * 20, player_speed=4.0, wake_name="hey_santro")
    h.wake.after = 10_000
    h.pipe.speak("Just say hey Santro.", "run_1")
    h.pipe.speak(LONG, "run_1", final=True)
    await h.until(lambda: h.pipe._saying == LONG)
    h.wake.after = 1
    await h.feed(read_wav(fixture("other_speech"))[: FRAME_SAMPLES * 20])  # 0.6 s later
    assert h.of("wake") == [] and h.pipe.state == "speaking"
    h.clock.t += 2
    h.wake.reset()
    await h.feed(read_wav(fixture("other_speech"))[: FRAME_SAMPLES * 20])
    assert h.of("wake"), "after that, the wake word works again"


async def test_santro_does_not_talk_over_the_user(make: Callable[..., Harness]) -> None:
    """A notification or another run's reply waits until the user has finished."""
    h = make(finals=["what is the weather"], player_speed=50.0)
    speech = read_wav(fixture("command"))
    await h.feed(speech[: FRAME_SAMPLES * 40])
    assert h.pipe.state == "listening"
    h.pipe.speak("The build passed.", "say_1", final=True)
    await h.feed(np.concatenate([speech[FRAME_SAMPLES * 40 :], SILENCE]))
    await h.until(lambda: bool(h.of("spoken")))
    assert [e.text for e in h.of("final")] == ["what is the weather"]
    assert h.states()[:3] == ["listening", "thinking", "speaking"]


async def test_an_answer_given_in_the_app_is_not_waited_for(make: Callable[..., Harness]) -> None:
    h = make(player_speed=50.0)
    h.wake.after = 10_000
    await start_reply(h, "Should I send it?", listen=True)
    await h.until(lambda: h.pipe.state == "listening")
    h.pipe.speak("Sent.", "run_1", final=True)
    await h.until(lambda: len(h.of("spoken")) == 2)
    assert h.states() == ["speaking", "listening", "speaking", "idle"]


@pytest.mark.parametrize("barge_in", [True, False])
async def test_a_question_is_answered_without_the_wake_word(
    make: Callable[..., Harness], barge_in: bool
) -> None:
    h = make(finals=["yes"], wake_name="hey_santro", barge_in=barge_in)
    h.wake.after = 10_000  # never fires
    await start_reply(h, "Should I send it?", listen=True)
    await h.until(lambda: h.pipe.state == "listening")
    assert h.of("spoken")[0].reply_id == "run_1", "the reply is over: what follows isn't stuck"
    await h.feed(np.concatenate([read_wav(fixture("command")), SILENCE]))
    await h.until(lambda: bool(h.of("final")))
    assert h.of("final")[0].text == "yes" and h.of("barge_in") == []
    h.pipe.speak("Okay, going ahead.", "say_1", final=True)
    await h.until(lambda: len(h.of("spoken")) == 2)
    assert h.pipe.state == "idle"


async def test_an_unanswered_question_goes_back_to_idle(make: Callable[..., Harness]) -> None:
    h = make(wake_name="hey_santro", listen_timeout_s=1.0)
    h.wake.after = 10_000
    await start_reply(h, "Should I send it?", listen=True)
    await h.until(lambda: h.pipe.state == "listening")
    await h.feed(SILENCE)
    assert h.pipe.state == "idle" and h.of("final") == []


async def test_push_to_talk_only_never_opens_the_microphone_by_itself(
    make: Callable[..., Harness],
) -> None:
    h = make(ptt_only=True)
    await start_reply(h, "Should I send it?", listen=True)
    await h.until(lambda: h.pipe.state == "idle")
    assert "listening" not in h.states()


@pytest.mark.parametrize("question", [True, False])
async def test_mute_outlasts_a_reply(make: Callable[..., Harness], question: bool) -> None:
    h = make(finals=["hey santro what time is it"], player_speed=50.0, wake_name="hey_santro")
    h.pipe.mute(True)
    await start_reply(h, "Should I send it?", listen=question)
    await h.until(lambda: bool(h.of("spoken")) and h.pipe.state != "speaking")
    await h.feed(read_wav(fixture("command")))
    assert h.states() == ["muted", "speaking", "muted"] and h.of("wake") == []
    h.pipe.mute(False)
    assert h.pipe.state == "idle"


async def test_unmuting_during_a_reply(make: Callable[..., Harness]) -> None:
    h = make(player_speed=4.0)
    h.pipe.mute(True)
    await start_reply(h, "The build passed.")
    h.pipe.mute(False)
    assert h.pipe.state == "speaking"
    await h.until(lambda: h.pipe.state == "idle")


async def test_every_dropped_reply_is_reported_once(make: Callable[..., Harness]) -> None:
    """The core waits for a queued question to be spoken, so it must hear that it never was."""
    h = make(finals=["stop"], player_speed=1.0)
    h.wake.after = 10_000
    h.pipe.speak(LONG, "run_1", final=True)
    h.pipe.speak("Should I send it?", "ask_1", final=True, listen=True)
    await h.until(lambda: h.pipe.state == "speaking")
    h.pipe.stop_speaking()
    await h.until(lambda: len(h.of("spoken")) == 2)
    await asyncio.sleep(0.1)
    assert sorted((e.reply_id, e.interrupted) for e in h.of("spoken")) == [
        ("ask_1", True),
        ("run_1", True),
    ]


async def test_a_reply_that_ends_during_the_check_still_listens(
    make: Callable[..., Harness],
) -> None:
    h = make(finals=["hey santro", "hey santro stop"], player_speed=1.0, wake_name="hey_santro")
    checking = asyncio.Event()
    transcribe = h.stt.transcribe

    def slow(audio: Any, *, partial: bool = False) -> str:
        if not partial and not checking.is_set():
            time.sleep(0.3)  # in the worker thread, like Whisper on a CPU
            checking.set()
        return transcribe(audio, partial=partial)

    h.stt.transcribe = slow  # type: ignore[method-assign]
    await start_reply(h, "Done.")
    speech = np.concatenate([read_wav(fixture("other_speech")), SILENCE])
    await h.feed(speech[: FRAME_SAMPLES * 20])
    await h.until(lambda: bool(h.of("spoken")) and h.pipe.state == "idle")
    assert not checking.is_set()
    await h.feed(speech[FRAME_SAMPLES * 20 :])
    await h.until(lambda: bool(h.of("final")))
    assert [e.text for e in h.of("final")] == ["stop"], "said twice, and used once"
    assert len(h.of("wake")) == 1 and len(h.of("barge_in")) == 1


async def test_stopping_a_question_does_not_listen(make: Callable[..., Harness]) -> None:
    h = make(player_speed=1.0)
    h.wake.after = 10_000
    await start_reply(h, "Should I send the long email to everyone?", listen=True)
    assert h.pipe.stop_speaking() is True
    await h.until(lambda: bool(h.of("spoken")))
    await asyncio.sleep(0.4)
    assert h.states() == ["speaking", "idle"]


async def test_push_to_talk(make: Callable[..., Harness]) -> None:
    h = make(finals=["set a timer"], ptt_only=True)
    await h.feed(read_wav(fixture("command")))
    assert h.of("wake") == [] and h.pipe.state == "idle", "ptt_only: no wake word"
    h.pipe.press()
    assert h.pipe.state == "listening"
    await h.feed(read_wav(fixture("command")))
    assert h.of("final") == [], "VAD end doesn't end a held PTT utterance"
    h.pipe.release()
    await h.until(lambda: bool(h.of("final")))
    assert h.of("final")[0].text == "set a timer"


async def test_ptt_keeps_everything_while_held(make: Callable[..., Harness]) -> None:
    """A quiet microphone may never trip the VAD; a held PTT still sends all of it to STT."""
    h = make(finals=["what time is it"], ptt_only=True)
    quiet = (np.random.default_rng(7).normal(0, 30, FRAME_SAMPLES * 60)).astype(np.int16)  # ~2 s
    h.pipe.press()
    await h.feed(quiet)
    h.pipe.release()
    await h.until(lambda: bool(h.of("final")))
    final_samples = [n for n, partial in h.stt.calls if not partial]
    assert final_samples and final_samples[-1] >= len(quiet), "the whole hold reaches STT"
    assert h.of("final")[0].text == "what time is it"


async def test_ptt_interrupts_speech(make: Callable[..., Harness]) -> None:
    h = make(player_speed=1.0)
    h.pipe.speak("A proactive reminder that takes a while to say out loud.", "brief", final=True)
    await h.until(lambda: h.pipe.state == "speaking")
    h.pipe.press()
    assert h.pipe.state == "listening"
    await h.until(lambda: bool(h.of("spoken")))
    assert h.of("spoken")[0].interrupted is True


async def test_no_speech_after_wake_returns_to_idle(make: Callable[..., Harness]) -> None:
    h = make(listen_timeout_s=1.0)
    await h.feed(SILENCE + 1)  # not digital silence, which the fake wake word ignores
    assert h.states()[:2] == ["listening", "idle"]
    assert h.of("final") == []


async def test_empty_transcript_goes_back_to_idle(make: Callable[..., Harness]) -> None:
    h = make(finals=[""])
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: len(h.states()) >= 3)
    assert h.of("final") == [] and h.states()[:3] == ["listening", "thinking", "idle"]


async def test_mute_drops_audio(make: Callable[..., Harness]) -> None:
    h = make(finals=["hello"])
    h.pipe.mute(True)
    await h.feed(read_wav(fixture("command")))
    assert h.states() == ["muted"] and h.of("wake") == []
    h.pipe.mute(False)
    assert h.pipe.state == "idle"
    h.pipe.disable()
    await h.feed(read_wav(fixture("command")))
    assert h.pipe.state == "disabled" and h.of("final") == []
    h.pipe.enable()
    assert h.pipe.state == "idle"


async def test_end_reply_without_speech(make: Callable[..., Harness]) -> None:
    h = make(finals=["do the thing"])
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: bool(h.of("final")))
    h.pipe.end_reply("run_x")  # nothing to say (e.g. the run failed silently)
    assert h.pipe.state == "idle"


async def test_stop_speaking_clears_the_queue(make: Callable[..., Harness]) -> None:
    h = make(player_speed=1.0)
    for i in range(3):
        h.pipe.speak(f"Sentence number {i} of a longer reply.", "r")
    await h.until(lambda: h.pipe.state == "speaking")
    assert h.pipe.stop_speaking() is True
    await h.until(lambda: bool(h.of("spoken")))
    assert h.pipe.state == "idle" and len(h.tts.spoken) <= 2
    assert h.pipe.stop_speaking() is False


async def test_max_utterance_is_enforced(make: Callable[..., Harness]) -> None:
    h = make(finals=["long"], max_utterance_s=2.0, end_silence_ms=3000)
    speech = read_wav(fixture("other_speech"))
    await h.feed(np.concatenate([speech, speech]))
    await h.until(lambda: bool(h.of("final")))
    assert h.of("final")[0].audio_ms <= 2600


async def test_mode_switch_waits_for_the_sentence_boundary(make: Callable[..., Harness]) -> None:
    h = make(player_speed=1.0)
    sentences = [f"Sentence number {i} of a longer reply." for i in range(3)]
    for text in sentences:
        h.pipe.speak(text, "r")
    h.pipe.end_reply("r")
    await h.until(lambda: h.pipe.state == "speaking")
    h.pipe.set_mode(MODES["work"])  # mid-sentence: no announcement, no earcon
    # Real-time playback of three sentences is about 4.5 s of audio: wait well past it.
    await h.until(lambda: bool(h.of("spoken")), timeout=20.0)
    assert h.tts.spoken.count(sentences[0]) == 1, "the playing sentence is not cut or redone"
    by_text = dict(zip(h.tts.spoken, h.tts.speeds, strict=True))
    assert by_text[sentences[0]] == 1.0
    assert by_text[sentences[2]] == 1.08, "later sentences use the new mode"
    assert h.of("spoken")[0].interrupted is False


async def test_mode_switch_announces_in_the_new_voice(make: Callable[..., Harness]) -> None:
    h = make()
    h.pipe.set_mode(MODES["light"], announce="Hi there, sunshine!", earcon=True)
    await h.until(lambda: bool(h.of("spoken")))
    assert h.tts.spoken == ["Hi there, sunshine!"]  # the earcon is generated, not synthesized
    assert h.tts.speeds == [1.05]
    assert h.pipe.mode.id == "light"


async def test_trained_wake_word_is_checked_against_the_transcript(
    make: Callable[..., Harness],
) -> None:
    h = make(finals=["Hey Santro, what is the weather"], wake_name="hey_santro")
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: bool(h.of("final")))
    assert h.of("final")[0].text == "what is the weather"


async def test_false_wake_is_dropped_without_reaching_the_core(
    make: Callable[..., Harness],
) -> None:
    h = make(finals=["what is the weather in chennai today"], wake_name="hey_santro")
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: len(h.states()) >= 3)
    assert h.of("final") == []
    assert h.states()[:3] == ["listening", "thinking", "idle"]


async def test_wake_phrase_alone_waits_for_the_request(make: Callable[..., Harness]) -> None:
    h = make(finals=["hey santro", "what time is it"], wake_name="hey_santro")
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: h.states() == ["listening", "thinking", "listening"])
    await h.feed(np.concatenate([read_wav(fixture("command")), SILENCE]))
    await h.until(lambda: bool(h.of("final")))
    assert [e.text for e in h.of("final")] == ["what time is it"]
    assert h.states()[:4] == ["listening", "thinking", "listening", "thinking"]


async def test_the_check_can_be_turned_off(make: Callable[..., Harness]) -> None:
    h = make(finals=["what is the weather"], wake_name="hey_santro", verify_wake=False)
    await h.feed(read_wav(fixture("command")))
    await h.until(lambda: bool(h.of("final")))
    assert h.of("final")[0].text == "what is the weather"
