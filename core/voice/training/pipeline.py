"""The end-to-end training run: synthesize → augment → embed → train → export → evaluate."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from voice.audio import SAMPLE_RATE, Int16, to_float
from voice.training import augment as aug
from voice.training.audio_io import iter_audio
from voice.training.evaluate import (
    false_triggers_per_hour,
    mine_false_windows,
    streaming_recall,
    trigger_times,
)
from voice.training.mlp import N_FEATURES, N_FRAMES, WakeMLP
from voice.training.phrases import ADVERSARIAL, SPEECH, WAKE_PHRASES
from voice.training.synth import Synth
from voice.wakeword import FeaturePipeline, WakeWordDetector, WakeWordFiles

Log = Callable[[str], object]


@dataclass
class TrainConfig:
    positives: int = 4000
    adversarial: int = 3000
    speech: int = 4000
    truncated: int = 1000
    noise: int = 1500
    conversation: int = 3000
    holdout: int = 200
    mining_minutes: float = 20.0
    mining_threshold: float = 0.1
    steps: int = 8000
    hidden: int = 128
    negative_weight: float = 3.0
    threshold: float = 0.5
    eval_minutes: float = 60.0
    max_false_per_hour: float | None = 1.0
    min_recall: float | None = 0.7
    seed: int = 0
    # optional real audio
    positives_dir: Path | None = None
    negatives_dir: Path | None = None
    negative_features: Path | None = None  # openWakeWord ACAV100M features (.npy)
    extra_negative_features: int = 200_000

    @classmethod
    def smoke(cls) -> TrainConfig:
        """Tiny, quick config for CI: proves the pipeline end to end, not model quality."""
        return cls(
            positives=24,
            adversarial=16,
            speech=16,
            truncated=8,
            noise=8,
            conversation=16,
            holdout=4,
            mining_minutes=0.5,
            steps=150,
            hidden=32,
            eval_minutes=0.5,
            max_false_per_hour=None,
            min_recall=None,
            extra_negative_features=2000,
        )


@dataclass
class Report:
    trained_at: str
    config: dict[str, Any]
    voices: int
    examples: dict[str, int]
    train_loss: float
    validation: dict[str, float]
    streaming: dict[str, float]
    timings_s: dict[str, float] = field(default_factory=dict)
    passed: bool = True
    problems: list[str] = field(default_factory=list)


def _last_frames(features: FeaturePipeline, clip: Int16) -> npt.NDArray[np.float32]:
    emb = features.embeddings(clip)
    if len(emb) < N_FRAMES:  # very short clip: pad at the front with the first frame
        pad = np.repeat(emb[:1] if len(emb) else np.zeros((1, N_FEATURES)), N_FRAMES - len(emb), 0)
        emb = np.concatenate([pad, emb]).astype(np.float32)
    return emb[-N_FRAMES:]


def _crop(x: npt.NDArray[np.float32], rng: np.random.Generator) -> npt.NDArray[np.float32]:
    if len(x) <= aug.CLIP_SAMPLES:
        return x
    start = int(rng.integers(0, len(x) - aug.CLIP_SAMPLES))
    return x[start : start + aug.CLIP_SAMPLES]


def _no_audio(option: str, folder: Path) -> str:
    """Stop before the hours-long synthesis when a folder you named holds nothing usable."""
    where = (
        "does not exist"
        if not folder.is_dir()
        else "has no readable audio (use .wav, .mp3, .m4a or .flac)"
    )
    return f"{option} {folder} {where}. Fix the folder, or leave the option out."


def run(
    config: TrainConfig,
    *,
    synth: Synth,
    feature_models: tuple[Path, Path],
    output: Path,
    log: Log = print,
    cache_dir: Path | None = None,
) -> Report:
    rng = np.random.default_rng(config.seed)
    features = FeaturePipeline(*feature_models)
    timings: dict[str, float] = {}
    clock = time.perf_counter()

    def lap(name: str) -> None:
        nonlocal clock
        now = time.perf_counter()
        timings[name] = round(now - clock, 1)
        clock = now

    # -- real audio -------------------------------------------------------------------
    background: list[npt.NDArray[np.float32]] = []
    if config.negatives_dir is not None:
        for path, audio in iter_audio(config.negatives_dir):
            if len(audio) > SAMPLE_RATE:
                background.append(to_float(audio))
                log(f"  negative audio: {path.name} ({len(audio) / SAMPLE_RATE:.0f} s)")
        if not background:
            raise ValueError(_no_audio("--negatives-dir", config.negatives_dir))
    recorded: list[npt.NDArray[np.float32]] = []
    if config.positives_dir is not None:
        recorded = [to_float(a) for _, a in iter_audio(config.positives_dir)]
        log(f"  your recordings of the wake phrase: {len(recorded)}")
        if not recorded:
            raise ValueError(_no_audio("--positives-dir", config.positives_dir))

    # -- examples ---------------------------------------------------------------------
    def build() -> tuple[
        npt.NDArray[np.float32], npt.NDArray[np.float64], dict[str, int], list[Int16]
    ]:
        log("Synthesizing and augmenting examples …")
        x_rows: list[npt.NDArray[np.float32]] = []
        y_rows: list[float] = []
        counts: dict[str, int] = {}
        holdout: list[Int16] = []

        def add(kind: str, clip: npt.NDArray[np.float32], label: float, *, align_end: bool) -> None:
            placed = aug.place(_crop(clip, rng), rng, align_end=align_end)
            x_rows.append(
                _last_frames(
                    features, aug.to_int16(aug.augment(placed, rng, background=background))
                )
            )
            y_rows.append(label)
            counts[kind] = counts.get(kind, 0) + 1

        def wake_clip() -> npt.NDArray[np.float32]:
            if recorded and rng.random() < 0.3:
                return recorded[int(rng.integers(0, len(recorded)))]
            return synth.say(str(rng.choice(WAKE_PHRASES)), rng)

        for _ in range(config.holdout):
            holdout.append(aug.to_int16(synth.say(str(rng.choice(WAKE_PHRASES)), rng) * 0.5))
        for i in range(config.positives):
            add("positive", wake_clip(), 1.0, align_end=True)
            if (i + 1) % 500 == 0:
                log(f"  positives {i + 1}/{config.positives}")

        def progress(kind: str, i: int, total: int) -> None:
            if (i + 1) % 500 == 0 or i + 1 == total:
                log(f"  {kind} {i + 1}/{total}")

        for i in range(config.truncated):  # "hey san…" must not wake Santro
            clip = wake_clip()
            add("truncated", clip[: int(len(clip) * rng.uniform(0.35, 0.7))], 0.0, align_end=True)
            progress("cut-off phrases", i, config.truncated)
        for i in range(config.adversarial):
            add(
                "adversarial",
                synth.say(str(rng.choice(ADVERSARIAL)), rng),
                0.0,
                align_end=bool(rng.random() < 0.5),
            )
            progress("near-miss phrases", i, config.adversarial)
        for i in range(config.speech):
            add("speech", synth.say(str(rng.choice(SPEECH)), rng), 0.0, align_end=False)
            progress("everyday sentences", i, config.speech)
        if config.conversation:  # windows cut from continuous conversation, like live audio
            talk = _conversation(synth, rng, config.conversation * 1.2, log=log)
            for _ in range(config.conversation):
                start = int(rng.integers(0, max(1, len(talk) - aug.CLIP_SAMPLES)))
                add("conversation", talk[start : start + aug.CLIP_SAMPLES], 0.0, align_end=False)
        log("  noise clips …")
        for _ in range(config.noise):
            kind = str(rng.choice(["white", "pink", "brown", "silence"]))
            base = (
                np.zeros(aug.CLIP_SAMPLES, np.float32)
                if kind == "silence"
                else aug.noise(kind, aug.CLIP_SAMPLES, rng) * 0.05
            )
            add("noise", base, 0.0, align_end=False)
        for source in background[: max(1, config.speech // 2)] if background else []:
            for _ in range(max(1, config.speech // (2 * max(1, len(background))))):
                add("your_audio", _crop(source, rng), 0.0, align_end=False)
        x = np.stack(x_rows).astype(np.float32)
        y = np.asarray(y_rows, dtype=np.float64)
        if config.negative_features is not None:
            bank = np.load(config.negative_features, mmap_mode="r")
            take = min(config.extra_negative_features, len(bank))
            rows = np.sort(rng.choice(len(bank), take, replace=False))
            extra = np.asarray(bank[rows], dtype=np.float32)[:, -N_FRAMES:, :]
            x = np.concatenate([x, extra])
            y = np.concatenate([y, np.zeros(len(extra))])
            counts["precomputed_negative"] = len(extra)
            log(f"  precomputed negatives: {len(extra)}")
        return x, y, counts, holdout

    cache_file = _cache_file(config, synth, background, recorded, cache_dir)
    cached = _load_dataset(cache_file)
    if cached is not None and cache_file is not None:
        log(f"Reusing the saved training data ({cache_file.name}); delete it to rebuild.")
        x, y, counts, holdout = cached
    else:
        x, y, counts, holdout = build()
        if cache_file is not None:
            _save_dataset(cache_file, x, y, counts, holdout)
            log(f"Saved the training data to {cache_file.name} for faster retries.")
    lap("data")

    # -- train ------------------------------------------------------------------------
    order = rng.permutation(len(x))
    split = max(1, int(len(x) * 0.1))
    val, train = order[:split], order[split:]
    log(f"Training on {len(train)} examples ({int(y[train].sum())} positive) …")
    model = WakeMLP(hidden=config.hidden, seed=config.seed)
    result = model.fit(
        x[train],
        y[train],
        steps=config.steps,
        negative_weight=config.negative_weight,
        seed=config.seed,
        log=log,
    )
    lap("train")
    if config.mining_minutes > 0:
        candidate = output.with_name(output.stem + ".candidate.onnx")
        model.export_onnx(candidate)
        miner = WakeWordDetector(
            WakeWordFiles(feature_models[0], feature_models[1], candidate, "hey_santro", False)
        )
        mining_audio = aug.to_int16(
            _conversation(synth, rng, config.mining_minutes * 60, log=log, label="mining")
        )
        mined = mine_false_windows(miner, mining_audio, threshold=config.mining_threshold)
        log(f"Hard negatives mined from {config.mining_minutes:g} min of speech: {len(mined)}")
        counts["mined"] = len(mined)
        if mined:
            hard = np.stack(mined).astype(np.float32)
            x = np.concatenate([x, hard, hard])  # twice: these are the costly mistakes
            y = np.concatenate([y, np.zeros(2 * len(hard))])
            train = np.concatenate([train, np.arange(len(x) - 2 * len(hard), len(x))])
            result = model.fit(
                x[train],
                y[train],
                steps=max(1, config.steps // 2),
                negative_weight=config.negative_weight,
                seed=config.seed + 1,
                log=log,
            )
        lap("mining")
    scores = model.predict(x[val])
    pos, neg = y[val] > 0.5, y[val] <= 0.5
    validation = {
        "recall": round(float((scores[pos] >= config.threshold).mean()) if pos.any() else 0.0, 3),
        "false_accept_rate": round(
            float((scores[neg] >= config.threshold).mean()) if neg.any() else 0.0, 4
        ),
    }

    # -- export -----------------------------------------------------------------------
    candidate = output.with_name(output.stem + ".candidate.onnx")
    model.export_onnx(candidate)
    _check_export(candidate, model, x[val][:64])
    lap("export")

    # -- streaming evaluation ---------------------------------------------------------
    log("Evaluating like the live detector …")
    detector = WakeWordDetector(
        WakeWordFiles(feature_models[0], feature_models[1], candidate, "hey_santro", False),
        threshold=config.threshold,
    )
    recall = streaming_recall(detector, holdout, threshold=config.threshold, rng=rng)
    stream, seconds = _negative_stream(config, synth, background, rng)
    hits = trigger_times(detector, stream, threshold=config.threshold)
    streaming = {
        "recall": recall,
        "eval_minutes": round(seconds / 60, 1),
        "false_triggers": len(hits),
        "false_triggers_per_hour": false_triggers_per_hour(len(hits), seconds),
    }
    lap("evaluate")

    problems: list[str] = []
    if (
        config.max_false_per_hour is not None
        and streaming["false_triggers_per_hour"] > config.max_false_per_hour
    ):
        rate = streaming["false_triggers_per_hour"]
        problems.append(f"{rate} false wakes/hour (limit {config.max_false_per_hour})")
    if config.min_recall is not None and recall < config.min_recall:
        problems.append(f"recall {recall} (minimum {config.min_recall})")
    report = Report(
        trained_at=datetime.now(UTC).isoformat(timespec="seconds"),
        config={k: str(v) if isinstance(v, Path) else v for k, v in asdict(config).items()},
        voices=synth.variety,
        examples=counts,
        train_loss=round(result.final_loss, 5),
        validation=validation,
        streaming=streaming,
        timings_s=timings,
        passed=not problems,
        problems=problems,
    )
    if problems:
        log("Not installing: " + "; ".join(problems))
        candidate.with_suffix(".json").write_text(json.dumps(asdict(report), indent=2))
    else:
        if output.exists():
            output.replace(output.with_name(output.stem + ".previous.onnx"))
        candidate.replace(output)
        output.with_suffix(".json").write_text(json.dumps(asdict(report), indent=2))
        log(f"Installed {output}")
    return report


_DATA_FIELDS = (
    "positives",
    "truncated",
    "adversarial",
    "speech",
    "conversation",
    "noise",
    "holdout",
    "seed",
    "extra_negative_features",
)


def _cache_file(
    config: TrainConfig,
    synth: Synth,
    background: list[npt.NDArray[np.float32]],
    recorded: list[npt.NDArray[np.float32]],
    cache_dir: Path | None,
) -> Path | None:
    """Where the generated training data is kept, named after everything that shapes it."""
    if cache_dir is None:
        return None
    key = {name: getattr(config, name) for name in _DATA_FIELDS}
    key["voices"] = synth.variety
    key["recorded"] = [len(a) for a in recorded]
    key["background"] = [len(a) for a in background]
    key["negative_features"] = str(config.negative_features)
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:12]
    return cache_dir / f"dataset-{digest}.npz"


def _save_dataset(
    path: Path,
    x: npt.NDArray[np.float32],
    y: npt.NDArray[np.float64],
    counts: dict[str, int],
    holdout: list[Int16],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as handle:
        np.savez(
            handle,
            x=x,
            y=y,
            counts=np.frombuffer(json.dumps(counts).encode(), dtype=np.uint8),
            holdout=np.concatenate(holdout) if holdout else np.zeros(0, np.int16),
            holdout_lengths=np.asarray([len(h) for h in holdout], dtype=np.int64),
        )
    tmp.replace(path)


def _load_dataset(
    path: Path | None,
) -> tuple[npt.NDArray[np.float32], npt.NDArray[np.float64], dict[str, int], list[Int16]] | None:
    if path is None or not path.exists():
        return None
    try:
        with np.load(path) as data:
            counts = {str(k): int(v) for k, v in json.loads(data["counts"].tobytes()).items()}
            cuts = np.cumsum(data["holdout_lengths"])[:-1]
            holdout = [h.astype(np.int16) for h in np.split(data["holdout"], cuts)]
            if not len(data["holdout_lengths"]):
                holdout = []
            return data["x"], data["y"], counts, holdout
    except (OSError, ValueError, KeyError):
        return None  # a damaged file is rebuilt, not trusted


def _conversation(
    synth: Synth,
    rng: np.random.Generator,
    seconds: float,
    *,
    log: Log | None = None,
    label: str = "conversation",
) -> npt.NDArray[np.float32]:
    """Continuous speech (everyday sentences and near misses) with pauses, at varied levels."""
    target = int(seconds * SAMPLE_RATE)
    parts: list[npt.NDArray[np.float32]] = []
    total = 0
    phrases = SPEECH + ADVERSARIAL
    next_report = 0.1
    while total < target:
        if log is not None and total >= next_report * target:
            log(f"  {label}: {round(100 * total / target)}% of {seconds / 60:.0f} min of speech")
            next_report += 0.1
        speech = synth.say(str(rng.choice(phrases)), rng)
        level = 10 ** (rng.uniform(-24, -10) / 20) / (aug.rms(speech) + 1e-9)
        gap = np.zeros(int(rng.uniform(0.1, 1.5) * SAMPLE_RATE), dtype=np.float32)
        parts.append(np.concatenate([speech * level, gap]).astype(np.float32))
        total += len(parts[-1])
    return np.concatenate(parts)[:target] if parts else np.zeros(0, np.float32)


def _negative_stream(
    config: TrainConfig,
    synth: Synth,
    background: list[npt.NDArray[np.float32]],
    rng: np.random.Generator,
) -> tuple[Int16, float]:
    """``eval_minutes`` of audio that should never wake Santro: your negative recordings if
    given, else synthetic conversation (with near misses) over noise."""
    target = int(config.eval_minutes * 60 * SAMPLE_RATE)
    parts: list[npt.NDArray[np.float32]] = []
    total = 0
    if background:
        for source in background:
            parts.append(source[: target - total])
            total += len(parts[-1])
            if total >= target:
                break
    if total < target:
        parts.append(_conversation(synth, rng, (target - total) / SAMPLE_RATE))
    stream = np.concatenate(parts)[:target]
    hiss = aug.noise("pink", len(stream), rng) * 10 ** (-50 / 20)
    return aug.to_int16(stream + hiss), len(stream) / SAMPLE_RATE


def _check_export(path: Path, model: WakeMLP, sample: npt.NDArray[np.float32]) -> None:
    """The exported graph must agree with the numpy model."""
    import onnxruntime as ort

    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    onnx_scores = session.run(None, {"input": sample.astype(np.float32)})[0].reshape(-1)
    diff = float(np.max(np.abs(onnx_scores - model.predict(sample))))
    if diff > 1e-4:
        raise RuntimeError(f"ONNX export differs from the trained model (max diff {diff})")


def evaluate_only(
    config: TrainConfig,
    *,
    synth: Synth,
    feature_models: tuple[Path, Path],
    model: Path,
    log: Log = print,
) -> dict[str, float]:
    """The false-trigger test (and recall on fresh synthetic phrases) for an existing model."""
    rng = np.random.default_rng(config.seed + 1)
    detector = WakeWordDetector(
        WakeWordFiles(feature_models[0], feature_models[1], model, model.stem, False),
        threshold=config.threshold,
    )
    background: list[npt.NDArray[np.float32]] = []
    if config.negatives_dir is not None:
        background = [to_float(a) for _, a in iter_audio(config.negatives_dir) if len(a)]
    log(f"Streaming {config.eval_minutes:g} minutes of audio that must not wake Santro …")
    stream, seconds = _negative_stream(config, synth, background, rng)
    hits = trigger_times(detector, stream, threshold=config.threshold)
    for at in hits[:20]:
        log(f"  false wake at {int(at // 60)}:{at % 60:04.1f}")
    positives = [
        aug.to_int16(synth.say(str(rng.choice(WAKE_PHRASES)), rng) * 0.5)
        for _ in range(config.holdout)
    ]
    return {
        "recall": streaming_recall(detector, positives, threshold=config.threshold, rng=rng),
        "eval_minutes": round(seconds / 60, 1),
        "false_triggers": len(hits),
        "false_triggers_per_hour": false_triggers_per_hour(len(hits), seconds),
    }
