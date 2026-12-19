# Training the "hey santro" wake word

Until you train it, Santro wakes on openWakeWord's pre-trained **"hey jarvis"**. This script
trains a small model for **"hey santro"** on your PC and installs it as
`~/.santro/wakeword/hey_santro.onnx`. The voice process picks it up the next time it starts
(`POST /voice/stop` then `/voice/start`, or restart Santro).

```bash
uv sync --extra voice --extra wakeword
uv run python models/wakeword/train_hey_santro.py
```

## How it works

The approach is openWakeWord's synthetic-data recipe, without torch. Everything runs locally,
and the only downloads are the Piper voices and openWakeWord's two feature models.

1. **Positives.** Piper says "hey santro" (with ",", "!", "?" variants) in ~1,000 voices: the
   multi-speaker LibriTTS-R (904 speakers), VCTK (109 UK accents) and L2-ARCTIC (24 speakers
   with Hindi, Mandarin, Korean, Spanish, Arabic and Vietnamese accents), plus several single
   UK and US voices. Speed (0.75–1.35×) and voice noise are random for every clip.
2. **Negatives.**
   - **Near misses:** "hey santa", "hey sandra", "hey central", "okay santro", "hey jarvis", …
   - **Cut-off positives:** "hey san…", which must not wake.
   - **Everyday sentences.**
   - **Windows cut from continuous conversation.**
   - **Noise and silence.**
3. **Augmentation.**
   - Random level.
   - Reverb from a synthetic room response.
   - Background noise at 3–25 dB SNR: white, pink or brown, or your own audio if you give it.
   - Positives are placed so the phrase ends in the last 0.3 s of the window, because the live
     model fires just after you finish saying it.
4. **Features.** The audio goes through the same openWakeWord front end the live detector uses:
   melspectrogram, then 96-d speech embeddings, giving the last 16 frames (about 1.3 s).
5. **Model.** A 2-layer MLP (1536 → 128 → 128 → 1) is trained with Adam in numpy, using
   balanced batches and false accepts weighted 3×.
6. **Hard-negative mining.** 20 minutes of synthetic conversation stream through the candidate
   model. Every window scoring ≥ 0.1 is added as a negative, and training continues.
7. **Export.** The model is written as ONNX (`input [batch,16,96] → score [batch,1]`). The export
   is checked against the numpy model, then evaluated **streamed in 80 ms chunks through the live
   detector** (see the next section).

The model is installed only if it passes these checks:

- **Recall ≥ 0.7** on held-out synthetic phrases.
- **At most 1 false wake per hour** on the false-trigger test.

Otherwise the previous model stays, and the report explains what fell short. A replaced model
is kept as `hey_santro.previous.onnx`.

## False-trigger test

```bash
uv run python models/wakeword/train_hey_santro.py --eval-only --eval-minutes 60
uv run python models/wakeword/train_hey_santro.py --eval-only --eval-minutes 60 --negatives-dir ~/Podcasts
```

This streams 60 minutes of audio that must never wake Santro. With `--negatives-dir` it uses your
own recordings: podcasts, TV, music, meetings. Use mp3, m4a, wav or flac; PyAV decodes them.
Otherwise it uses synthetic conversation full of near misses. It prints every false wake with
its timestamp, the false wakes per hour, and recall on fresh synthetic phrases. The exit code is
1 if false wakes exceed `--max-false-per-hour` (default 1).

Real audio is the honest test. Synthetic speech is cleaner than a room with a TV on.

## It trained but was not installed (too many false wakes)

The model is kept as `hey_santro.candidate.onnx`. Test it at a stricter score without retraining
(about 10 minutes):

```bash
uv run python models/wakeword/train_hey_santro.py --eval-only --eval-minutes 60 --threshold 0.8 --output ~/.santro/wakeword/hey_santro.candidate.onnx
```

If it passes, copy it over `hey_santro.onnx` and set `[voice] sensitivity = 0.0`, which is the live
score of 0.8 (`0.8 - 0.6 × sensitivity`). Retrain only if no threshold passes.

### Using a model that failed the false-wake gate

The gate (1 false wake per hour) is strict because a false wake used to start a request.
With the wake-phrase check (`docs/VOICE.md`) a false wake only costs a moment of "listening", so
a candidate with high recall can be installed by hand. Copy it and use a high threshold
(`[voice] sensitivity = 0.0` means a score of 0.8):

```bash
Copy-Item $HOME\.santro\wakeword\hey_santro.candidate.onnx $HOME\.santro\wakeword\hey_santro.onnx
```

Then watch `voice.wake_rejected` in `~/.santro/logs/voice.jsonl` to see how often it fires falsely.
To go back to "hey jarvis", delete `hey_santro.onnx`.

## Retrying quickly

The generated training data is saved next to the model (`~/.santro/wakeword/cache/dataset-*.npz`,
named after the settings that shape it). A retry that only changes training (`--steps`,
`--threshold`, `--negative-weight`) reuses it and skips the long synthesis, so it takes minutes.
Changing `--positives`, your recordings or your background audio builds a new set.
`--negative-weight 8` makes false wakes cost more, which trades a little recall for fewer of them.

## Recording your own clips

```bash
uv run --extra voice python models/wakeword/record_hey_santro.py
```

It asks for 40 clips (change with `--count`), suggests a different way of saying it each time,
and redoes any clip that is too quiet or has no speech. They are saved as WAV in
`~/hey_santro_recordings`; train with `--positives-dir` pointing there. A folder given to
`--positives-dir` or `--negatives-dir` that is missing or empty stops the run at once.

### Recording background audio

Real background sound teaches the model what must **not** wake Santro. To record it from your
microphone while you work, talk or watch videos (60 minutes by default, saved every five minutes):

```bash
uv run --extra voice python models/wakeword/record_background.py --out D:\SANTRO\my_background
```

Then train with `--negatives-dir D:\SANTRO\my_background`. Do not say "hey santro" while it runs.

## Making it better

| Option | Effect |
|---|---|
| `--positives-dir ~/hey_santro_recordings` | 20–50 recordings of *you* saying "hey santro" (phone voice memos are fine; vary distance and tone). They make up 30% of positives and are augmented like the rest. The single biggest improvement. |
| `--negatives-dir ~/Podcasts` | Real background audio: mixed under the training clips, used as negatives, and used for the false-trigger test. |
| `--negative-features openwakeword_features_ACAV100M_2000_hrs_16bit.npy` | openWakeWord's 2,000 hours of precomputed negative features (~17 GB, from the `davidscripka/openwakeword_features` dataset on Hugging Face). 200,000 random windows are added. The standard way to get false wakes well below one per day. |
| `--steps 16000`, `--positives 8000` | More training; slower. |
| `--cuda` | Synthesize on an NVIDIA GPU (needs `onnxruntime-gpu` in place of `onnxruntime`). |

If it still wakes too easily or not easily enough, adjust `[voice] sensitivity` in
`santro.toml` before retraining.

## What you will see

Nothing is downloaded after the first run (voices and feature models are cached). The run is CPU
work: Piper speaks about 12,000 clips, and the script prints progress for each batch:
`positives`, `cut-off phrases`, `near-miss phrases`, `everyday sentences`, `conversation`, then
`Training on N examples`, `mining` and the final report. On a laptop the speech stages take the
longest. If a line has not changed for ten minutes, check that `python` is busy in Task Manager.

## Expected runtime

These are estimates for the default config. The script prints the real time for each stage
(`data`, `train`, `mining`, `export`, `evaluate`), so you can compare.

| Machine | Time | Where it goes |
|---|---|---|
| 8-core desktop CPU | ~35–50 min | Synthesizing ~5.5 h of speech (~25 min), embeddings (~5 min), 60-min streaming test (~2–3 min), training (~2 min) |
| CPU + NVIDIA GPU (`--cuda`, `onnxruntime-gpu`) | ~15–20 min | Synthesis is the part the GPU speeds up |
| Laptop, 4 cores | ~1.5 h | |
| `--smoke` (CI) | ~2–4 min | 1 Piper voice, ~100 clips, 150 steps. Checks the pipeline end to end, not model quality |

Downloads on the first run: ~600 MB of Piper voices into `~/.santro/models/voice/piper-training`.
Peak memory is about 2 GB, or more with `--negative-features`, which is memory-mapped.

## Files

- `train_hey_santro.py`: the command-line entry point.
- `core/voice/training/`: phrases, Piper synthesis, augmentation, the MLP and its ONNX export,
  and evaluation. Unit tests are in `core/tests/voice/test_training.py`.
- Output: `~/.santro/wakeword/hey_santro.onnx` plus `hey_santro.json` (config, example counts,
  validation and streaming metrics, timings).

Licenses: Piper voices carry their own licenses (mostly MIT or CC BY 4.0; see each voice's
`MODEL_CARD`). The openWakeWord feature models are Apache-2.0. A model you train is yours.
