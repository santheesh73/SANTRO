"""``python -m voice wakephrase``: scoring, the phrase check and the summary, with fakes."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from voice.audio import FRAME_SAMPLES, Int16
from voice.stt import FakeSTT
from voice.wakephrase import Attempt, evaluate, summary


class Scripted:
    """A detector that returns one scripted score per frame."""

    name = "hey_santro"

    def __init__(self, scores: list[float], threshold: float = 0.8) -> None:
        self.scores = scores
        self.threshold = threshold
        self.index = 0

    def __call__(self, samples: Int16) -> float:
        score = self.scores[self.index] if self.index < len(self.scores) else 0.0
        self.index += 1
        return score

    def reset(self) -> None:
        self.index = 0


def frames(count: int) -> list[Int16]:
    return [np.zeros(FRAME_SAMPLES, dtype=np.int16) for _ in range(count)]


def test_a_real_wake_with_the_phrase_passes() -> None:
    wake = Scripted([0.1, 0.95, 0.2])
    result = evaluate(frames(3), wake, FakeSTT(["Hey Santro, what time is it"]), "hey_santro")
    assert result == Attempt(0.95, 1, "Hey Santro, what time is it", True)


def test_a_wake_without_the_phrase_is_dropped() -> None:
    result = evaluate(frames(3), Scripted([0.9]), FakeSTT(["see you tomorrow"]), "hey_santro")
    assert result.wakes == 1 and not result.passed


def test_a_score_under_the_threshold_does_not_wake() -> None:
    result = evaluate(frames(3), Scripted([0.5, 0.6]), FakeSTT(["hey santro"]), "hey_santro")
    assert result.wakes == 0 and result.peak_score == 0.6


def test_one_phrase_counts_as_one_wake() -> None:
    result = evaluate(frames(40), Scripted([0.9] * 10), FakeSTT(["hey santro"]), "hey_santro")
    assert result.wakes == 1


def test_the_fallback_model_skips_the_transcript() -> None:
    stt = FakeSTT(["hey santro"])
    result = evaluate(frames(2), Scripted([0.9]), stt, "hey_santro", verify=False)
    assert result.transcript == "" and stt.calls == []


def test_the_summary_counts_each_stage() -> None:
    attempts = [
        Attempt(0.9, 1, "hey santro what time", True),
        Attempt(0.9, 1, "hey sandra", False),
        Attempt(0.3, 0, "hey santro", True),
    ]
    text = summary(attempts)
    assert (
        "woke on 2 of 3" in text and "accepted 1 of 3" in text and "heard the phrase in 2" in text
    )
    assert "Missed wakes" in text and "Dropped wakes" in text
    assert summary([]) == "No attempts."


@pytest.mark.parametrize(("flags", "hinted"), [([], False), (["--prompt"], True)])
def test_the_command_line_builds_whisper_with_or_without_the_hint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    flags: list[str],
    hinted: bool,
) -> None:
    import voice.__main__ as entry
    import voice.stt
    import voice.wakephrase
    from voice.ipc import VoiceConfig

    (tmp_path / "hey_santro.onnx").write_bytes(b"")
    config = VoiceConfig(model_dir=str(tmp_path), wakeword_dir=str(tmp_path))
    built: dict[str, object] = {}

    class RecordingSTT(FakeSTT):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__()
            built.update(kwargs)

    def fake_run(**kwargs: object) -> int:
        built["attempts"] = kwargs["attempts"]
        return 0

    monkeypatch.setattr(entry, "_config_from_settings", lambda: config)
    monkeypatch.setattr(voice.stt, "WhisperSTT", RecordingSTT)
    monkeypatch.setattr(voice.wakephrase, "run", fake_run)
    assert entry.main(["wakephrase", "--attempts", "3", *flags]) == 0
    assert built["attempts"] == 3
    assert built["initial_prompt"] == ("Hey Santro." if hinted else None)
