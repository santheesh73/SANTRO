"""Wake-word training (``voice.training``): the numpy MLP and its ONNX export, augmentation,
audio decoding, streaming evaluation, and the whole pipeline on a tiny config.

The pipeline test uses a fake synthesizer that replays the WAV fixtures ("hey jarvis" stands
in for the wake phrase) through the real openWakeWord feature models; CI's ``--smoke`` job runs
the real script with Piper voices.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from tests.voice.conftest import fixture
from voice.audio import SAMPLE_RATE, read_wav, resample, to_float
from voice.training import augment as aug
from voice.training.audio_io import audio_files, decode
from voice.training.evaluate import false_triggers_per_hour, trigger_times
from voice.training.mlp import N_FEATURES, N_FRAMES, WakeMLP
from voice.training.phrases import WAKE_PHRASES
from voice.training.pipeline import (
    TrainConfig,
    _cache_file,
    _load_dataset,
    _save_dataset,
    evaluate_only,
    run,
)

onnx = pytest.importorskip("onnx")


class FixtureSynth:
    """'Says' the wake phrase as the hey_jarvis recording and anything else as other speech,
    at a random speed, like Piper's length_scale."""

    variety = 1

    def __init__(self) -> None:
        self.wake = to_float(read_wav(fixture("hey_jarvis")))
        self.other = [to_float(read_wav(fixture(n))) for n in ("command", "other_speech")]

    def say(self, text: str, rng: np.random.Generator) -> np.ndarray:  # type: ignore[type-arg]
        source = self.wake if text in WAKE_PHRASES else self.other[int(rng.integers(0, 2))]
        speed = rng.uniform(0.85, 1.15)
        return resample(source, round(SAMPLE_RATE * speed), SAMPLE_RATE)


def test_mlp_learns_and_exports_identically(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    x = rng.standard_normal((400, N_FRAMES, N_FEATURES)).astype(np.float32)
    y = (x[:, -4:, :8].mean(axis=(1, 2)) > 0).astype(np.float64)
    model = WakeMLP(hidden=32, seed=0)
    report = model.fit(x, y, steps=400, negative_weight=1.0)
    accuracy = ((model.predict(x) >= 0.5) == (y > 0.5)).mean()
    assert accuracy > 0.9 and report.history[-1] < report.history[0]

    path = tmp_path / "m.onnx"
    model.export_onnx(path)
    import onnxruntime as ort

    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    (inp,) = session.get_inputs()
    assert (inp.name, inp.shape[1:]) == ("input", [N_FRAMES, N_FEATURES])
    out = session.run(None, {"input": x[:32]})[0]
    assert out.shape == (32, 1)
    assert np.allclose(out[:, 0], model.predict(x[:32]), atol=1e-5)


def test_mlp_needs_both_classes() -> None:
    with pytest.raises(ValueError, match="both"):
        WakeMLP(hidden=8).fit(np.zeros((4, N_FRAMES, N_FEATURES), np.float32), np.ones(4), steps=1)


def test_augmentation() -> None:
    rng = np.random.default_rng(0)
    clip = np.ones(SAMPLE_RATE // 2, dtype=np.float32) * 0.1
    end = aug.place(clip, rng, align_end=True, jitter_s=0.0)
    assert len(end) == aug.CLIP_SAMPLES and end[-1] == pytest.approx(0.1)
    anywhere = aug.place(np.ones(aug.CLIP_SAMPLES * 2, np.float32), rng, align_end=False)
    assert len(anywhere) == aug.CLIP_SAMPLES
    for kind in ("white", "pink", "brown"):
        assert aug.rms(aug.noise(kind, 16000, rng)) == pytest.approx(1.0, rel=1e-3)
    assert len(aug.reverb(clip, rng)) == len(clip)
    out = aug.augment(end, rng)
    assert out.dtype == np.float32 and np.abs(out).max() <= 1.0
    assert aug.to_int16(np.array([2.0, -2.0], np.float32)).tolist() == [32767, -32767]


def test_decode_any_audio_file(tmp_path: Path) -> None:
    samples = decode(fixture("command"))
    assert np.array_equal(samples, read_wav(fixture("command")))
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "clip.WAV").write_bytes(fixture("noise").read_bytes())
    (tmp_path / "notes.txt").write_text("not audio")
    assert [p.name for p in audio_files(tmp_path)] == ["clip.WAV"]


class ScriptedDetector:
    def __init__(self, scores: list[float]) -> None:
        self.scores = scores
        self.i = 0

    def reset(self) -> None:
        self.i = 0

    def __call__(self, _chunk: np.ndarray) -> float:  # type: ignore[type-arg]
        score = self.scores[self.i] if self.i < len(self.scores) else 0.0
        self.i += 1
        return score


def test_trigger_counting_has_a_refractory_period() -> None:
    # 80 ms chunks: a burst of high scores counts once; a second burst 2 s later counts again.
    scores = [0.0] * 5 + [0.9] * 6 + [0.0] * 25 + [0.8] * 3
    detector = ScriptedDetector(scores)
    audio = np.zeros(1280 * len(scores), dtype=np.int16)
    times = trigger_times(detector, audio, threshold=0.5)  # type: ignore[arg-type]
    assert times == [0.48, 2.96]
    assert false_triggers_per_hour(2, 1800) == 4.0


@pytest.mark.timeout(300)  # four full pipeline runs; a slow Windows runner needs more than 120 s
def test_pipeline_end_to_end(wake_models: Path, tmp_path: Path) -> None:
    features = (
        wake_models / "openwakeword" / "melspectrogram.onnx",
        wake_models / "openwakeword" / "embedding_model.onnx",
    )
    config = TrainConfig(
        positives=60,
        adversarial=20,
        speech=30,
        truncated=15,
        noise=15,
        conversation=30,
        holdout=8,
        steps=400,
        hidden=32,
        eval_minutes=0.5,
        mining_minutes=0.5,
        max_false_per_hour=None,
        min_recall=None,
    )
    output = tmp_path / "wakeword" / "hey_santro.onnx"
    lines: list[str] = []
    report = run(
        config, synth=FixtureSynth(), feature_models=features, output=output, log=lines.append
    )
    assert report.passed and output.exists()
    saved = json.loads(output.with_suffix(".json").read_text())
    assert saved["examples"]["positive"] == 60 and saved["examples"]["truncated"] == 15
    assert report.validation["recall"] >= 0.8, report.validation
    assert report.validation["false_accept_rate"] <= 0.1, report.validation
    assert report.streaming["recall"] >= 0.5, report.streaming
    assert report.streaming["eval_minutes"] == 0.5
    assert any("Installed" in line for line in lines)

    # The installed model is what the live detector will load.
    from voice.wakeword import resolve_models

    files = resolve_models(wake_models, output.parent, "hey_santro")
    assert (files.model, files.fallback) == (output, False)

    again = evaluate_only(
        config, synth=FixtureSynth(), feature_models=features, model=output, log=lines.append
    )
    assert set(again) == {"recall", "eval_minutes", "false_triggers", "false_triggers_per_hour"}

    # A run that misses its targets keeps the previous model.
    strict = TrainConfig(**{**config.__dict__, "steps": 5, "min_recall": 1.01, "mining_minutes": 0})
    failed = run(
        strict, synth=FixtureSynth(), feature_models=features, output=output, log=lines.append
    )
    assert not failed.passed and "recall" in failed.problems[0]
    assert json.loads(output.with_suffix(".json").read_text())["passed"] is True, "kept"

    # With a cache folder, the data is built once; a retry with other training settings reuses it.
    cache = tmp_path / "cache"
    first: list[str] = []
    run(
        config,
        synth=FixtureSynth(),
        feature_models=features,
        output=output,
        log=first.append,
        cache_dir=cache,
    )
    assert any("Saved the training data" in line for line in first)
    retry: list[str] = []
    retried = TrainConfig(**{**config.__dict__, "steps": 50})
    run(
        retried,
        synth=FixtureSynth(),
        feature_models=features,
        output=output,
        log=retry.append,
        cache_dir=cache,
    )
    assert any("Reusing the saved training data" in line for line in retry)
    assert not any("positives 500" in line for line in retry)


def test_cli_parses() -> None:
    import importlib.util
    import sys

    script = Path(__file__).parents[3] / "models" / "wakeword" / "train_hey_santro.py"
    spec = importlib.util.spec_from_file_location("train_hey_santro", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["train_hey_santro"] = module
    spec.loader.exec_module(module)
    args = module.build_parser().parse_args(["--smoke", "--eval-minutes", "2", "--seed", "3"])
    assert (args.smoke, args.eval_minutes, args.seed) == (True, 2.0, 3)


def test_training_data_is_cached_and_reloaded(tmp_path: Path) -> None:
    x = np.random.default_rng(0).random((5, N_FRAMES, N_FEATURES)).astype(np.float32)
    y = np.asarray([1.0, 0.0, 0.0, 1.0, 0.0])
    counts = {"positive": 2, "speech": 3}
    holdout = [np.arange(10, dtype=np.int16), np.arange(7, dtype=np.int16)]
    path = tmp_path / "cache" / "dataset.npz"
    _save_dataset(path, x, y, counts, holdout)
    loaded = _load_dataset(path)
    assert loaded is not None
    lx, ly, lcounts, lholdout = loaded
    assert np.array_equal(lx, x) and np.array_equal(ly, y) and lcounts == counts
    assert [len(h) for h in lholdout] == [10, 7]
    path.write_bytes(b"not a numpy file")
    assert _load_dataset(path) is None  # a damaged file is rebuilt, never trusted
    assert _load_dataset(tmp_path / "missing.npz") is None


def test_cache_name_follows_the_data_settings(tmp_path: Path) -> None:
    synth = FixtureSynth()
    a = _cache_file(TrainConfig(), synth, [], [], tmp_path)
    b = _cache_file(TrainConfig(positives=10), synth, [], [], tmp_path)
    c = _cache_file(TrainConfig(steps=1), synth, [], [], tmp_path)  # steps do not change the data
    assert a is not None and b is not None and a != b and a == c
    assert _cache_file(TrainConfig(), synth, [], [], None) is None


def test_an_empty_audio_folder_stops_before_the_long_synthesis(
    wake_models: Path, tmp_path: Path
) -> None:
    features = (
        wake_models / "openwakeword" / "melspectrogram.onnx",
        wake_models / "openwakeword" / "embedding_model.onnx",
    )
    empty = tmp_path / "recordings"
    empty.mkdir()
    for option, config in (
        ("--positives-dir", TrainConfig(positives_dir=empty)),
        ("--negatives-dir", TrainConfig(negatives_dir=tmp_path / "missing")),
    ):
        with pytest.raises(ValueError, match=option):
            run(config, synth=FixtureSynth(), feature_models=features, output=tmp_path / "m.onnx")


def test_recorder_keeps_only_clips_with_speech(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util

    import voice.mictest as mictest
    import voice.vad as vad_module

    script = Path(__file__).parents[3] / "models" / "wakeword" / "record_hey_santro.py"
    spec = importlib.util.spec_from_file_location("record_hey_santro", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    loud = np.full(512, 8000, dtype=np.int16)
    quiet = np.full(512, 3, dtype=np.int16)
    takes = iter([[quiet] * 5, [loud] * 5, [loud] * 5])  # the first is too quiet: redone

    async def fake_record(_device: str | None, _seconds: float) -> list[np.ndarray]:  # type: ignore[type-arg]
        return next(takes)

    monkeypatch.setattr(mictest, "record", fake_record)
    monkeypatch.setattr(vad_module, "SileroVAD", lambda: lambda _frame: 0.9)
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    out = tmp_path / "clips"
    assert module.main(["--out", str(out), "--count", "2"]) == 0
    assert sorted(p.name for p in out.glob("*.wav")) == ["hey_santro_001.wav", "hey_santro_002.wav"]


def test_background_recorder_saves_chunks_and_skips_silence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util

    import voice.mictest as mictest

    script = Path(__file__).parents[3] / "models" / "wakeword" / "record_background.py"
    spec = importlib.util.spec_from_file_location("record_background", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    loud = np.full(512, 4000, dtype=np.int16)
    silent = np.zeros(512, dtype=np.int16)
    takes = iter([[loud] * 4, [silent] * 4, [loud] * 4])

    async def fake_record(_device: str | None, _seconds: float) -> list[np.ndarray]:  # type: ignore[type-arg]
        return next(takes)

    monkeypatch.setattr(mictest, "record", fake_record)
    out = tmp_path / "bg"
    assert module.main(["--out", str(out), "--minutes", "15", "--chunk", "5"]) == 0
    assert sorted(p.name for p in out.glob("*.wav")) == ["background_001.wav", "background_002.wav"]
