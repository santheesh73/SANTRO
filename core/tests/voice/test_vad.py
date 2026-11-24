"""Silero VAD (vendored model) on the WAV fixtures, and the start/end segmenter."""

from __future__ import annotations

import pytest

from tests.voice.conftest import fixture
from voice.audio import FRAME_MS, frames, read_wav
from voice.vad import Segmenter, SileroVAD, VadEvent

# Speech in each fixture starts at (ms), measured from the waveform.
ONSETS = {"hey_jarvis": 846, "command": 1027, "other_speech": 691}


def segments(name: str) -> list[tuple[str, int]]:
    vad, segmenter = SileroVAD(), Segmenter()
    events = []
    for index, frame in enumerate(frames(read_wav(fixture(name)))):
        event = segmenter.update(vad(frame))
        if event is not None:
            events.append((event.value, (index + 1) * FRAME_MS))
    return events


@pytest.mark.parametrize("name", sorted(ONSETS))
def test_speech_is_segmented(name: str) -> None:
    events = segments(name)
    assert [kind for kind, _ in events] == ["start", "end"], events
    start, end = events[0][1], events[1][1]
    assert 0 <= start - ONSETS[name] <= 200, "speech start detected within 200 ms"
    assert end - start > 500


def test_noise_and_silence_are_not_speech() -> None:
    assert segments("noise") == []
    vad = SileroVAD()
    import numpy as np

    assert max(vad(np.zeros(512, dtype=np.int16)) for _ in range(20)) < 0.1


def test_two_utterances() -> None:
    kinds = [kind for kind, _ in segments("wake_then_command")]
    assert kinds == ["start", "end", "start", "end"]


def test_segmenter_hysteresis() -> None:
    seg = Segmenter(threshold=0.5, min_speech_ms=96, min_silence_ms=160)
    assert [seg.update(p) for p in (0.9, 0.9)] == [None, None]
    assert seg.update(0.9) is VadEvent.START
    # a dip that isn't long enough doesn't end the utterance; 0.4 is inside the hysteresis band
    assert [seg.update(p) for p in (0.2, 0.2, 0.4, 0.9)] == [None] * 4
    assert [seg.update(0.1) for _ in range(5)][-1] is VadEvent.END
    assert not seg.speaking


def test_frame_size_is_enforced() -> None:
    import numpy as np

    with pytest.raises(ValueError, match="512"):
        SileroVAD()(np.zeros(100, dtype=np.int16))
