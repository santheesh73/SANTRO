# Santro voice

Santro listens and speaks through a separate process, `python -m voice`, which the core starts and
supervises. Audio never leaves your PC; the only network access is the one-time model download.

```
 mic 16 kHz ─► Silero VAD ─► openWakeWord ─► faster-whisper ──final──► core: user message + run
                  │               ("hey jarvis" until                          │ assistant tokens
                  │                hey_santro is trained)                      ▼
 speaker ◄── player ◄── Kokoro / Piper TTS ◄── sentence queue ◄── sentence splitter (core)
                  ▲
                  └── barge-in: you say the wake word over Santro → playback stops → listening

 core ⇄ voice: ZeroMQ on 127.0.0.1 (PUB events + REP commands), per-launch token
```

States (the app's orb): `idle` → wake word → `listening` → end of speech → `thinking` → reply →
`speaking` → `idle`. `muted` drops microphone audio; `disabled` means the process isn't running.

## Install

```bash
uv sync --extra voice                 # numpy, onnxruntime, faster-whisper, Kokoro, Piper, ZeroMQ
uv run python -m voice setup          # models for your profile (once)
uv run python -m voice check          # "All voice models are present."
```

Linux only: `sudo apt install libportaudio2` (Windows and macOS wheels bundle PortAudio).
Keep `--extra voice` on later `uv sync` runs; a plain `uv sync` removes the voice packages.

What `setup` downloads (into `~/.santro/models/voice/`), per profile:

| Profile | Speech-to-text | Text-to-speech | Approx. size |
|---|---|---|---|
| turbo | faster-whisper `small` (CUDA float16; CPU int8 if no GPU) | Kokoro `kokoro-v1.0.onnx`, voice `bm_george` | ~800 MB |
| balanced | faster-whisper `small` (int8) | Kokoro, voice `bm_george` | ~800 MB |
| lite | faster-whisper `base` (int8, CPU) | Piper `en_GB-alan-medium` | ~200 MB |

All profiles also get the openWakeWord feature models and `hey_jarvis` (~4 MB). Silero VAD ships
inside Santro. On lite, `setup` also fetches a spare Piper voice of each gender (Alan and Jenny,
~60 MB each), so switching between a male and a female voice works offline; Kokoro keeps every
voice in its one voices file.

The core starts voice automatically when `[voice] enabled = true` (default). Otherwise use the app,
or `POST /voice/start`. Without the extra or the models, `/health` shows `voice.available=false`
with the reason.

## Using it

- **Wake word:** say **"hey jarvis"** until you train **"hey santro"** (about 40 minutes on a
  desktop CPU, see `models/wakeword/README.md`):
  `uv sync --extra voice --extra wakeword` then
  `uv run python models/wakeword/train_hey_santro.py`. Santro switches to it on the next start.
- **Push-to-talk:** hold the app's talk button (`POST /voice/ptt/start` … `/voice/ptt/stop`). Set
  `[voice] ptt_only = true` to turn the wake word off entirely.
- **Barge-in:** say the wake word while Santro is speaking: **"hey santro, stop"**, or straight on
  with the next question. Santro gets quieter while it checks that it really heard the phrase,
  then stops and listens. Ordinary talking doesn't interrupt it: on open speakers the microphone
  hears Santro too, and it would interrupt and answer itself. Push-to-talk and the app's stop
  button still stop it at once. `[voice] barge_in = false` turns the wake word off while it speaks.
- **Approvals:** for a `write` action Santro says what it is about to do and asks "Should I?", then
  listens: just say **"yes"** or **"no"**, no wake word needed. Only a plain yes counts; "yes, but
  wait" is a no, and an unclear answer is asked again (twice, then it is left to the app). With
  several approvals waiting, they are asked one after the other. If you don't answer in time, say
  the wake word and then "yes" or "no", or use the app.
  `dangerous` actions, and anything influenced by web pages or emails, are approved in the app only.
- **When something fails** Santro says why in a few words ("My AI model isn't running. Start
  Ollama, then ask me again."); the app shows the details.
- **Does it hear me?** `uv run --extra voice python -m voice mic` records 3 seconds and says
  whether the microphone gives silence, very quiet sound, or speech (and which device it used).
- **Devices:** `uv run python -m voice devices` (or `GET /voice/devices`) lists ids; put one in
  `[voice] input_device` / `output_device`. `null` means the system default.
- **Male or female voice:** say or type **"use a female voice"**, "switch to a male voice", "speak
  in a woman's voice", or "change your voice" (switches to the other one). The next sentence
  Santro speaks uses it; nothing restarts. The app's Settings → Models → **Voice** lists the
  choices for your engine (`GET /voice/voices`):

  | Engine (profiles) | Male | Female |
  |---|---|---|
  | Kokoro (turbo, balanced) | George (British, default), Lewis (British), Michael (American) | Emma (British, default), Heart (American), Bella (American) |
  | Piper (lite) | Alan (British, default), Ryan (American) | Jenny (British, default), Amy (American) |

  A Piper voice that isn't downloaded yet is marked "(not downloaded)": run
  `uv run --extra voice python -m voice setup` once (a PC set up before this feature needs that for
  Jenny). Any other Kokoro or Piper voice still works by name in `[models] tts_voice`, followed
  by `setup` for Piper.
- **Voice modes:** say "monster mode", "light mode", "work mode" or "back to normal" (Tanglish
  works too: "monster mode podu"). A mode changes the voice, effects and wording, never what
  Santro may do; it takes effect at the next sentence. Switch from the app's Home chips,
  Ctrl+Alt+M or Ctrl+Alt+1–4, the tray's **Mode** menu, `santro mode set …` or Telegram `/mode`.
  Hear them all with `uv run --extra voice python scripts/audition_modes.py`. Everything else
  (editing, custom modes, auto-switch by time): [features/voice-modes](features/voice-modes/README.md).
- **Sensitivity:** `[voice] sensitivity` 0..1 maps to a wake threshold of 0.8..0.2 (default 0.5).

Voice conversations go to a session called **Voice**, like any other chat.

### Tuning (voice process defaults)

| Knob | Default | Meaning |
|---|---|---|
| VAD threshold | 0.5 | speech probability that counts as speech while listening |
| End of speech | 700 ms | silence that ends an utterance |
| Listen timeout | 6 s | after the wake word, give up if you don't start talking |
| Partials | every 500 ms | live transcript while you speak |
| Interruption check | 1.5 s | audio transcribed when the wake word fires over a reply |
| Volume meanwhile | 40 % | low enough to notice, loud enough to follow if it was a false alarm |

### The wake-phrase check

A trained `hey_santro` model is deliberately loose, so it never misses you but also fires on speech
that sounds close. When it is the model in use, the voice process keeps the last 2.5 s of audio,
and after you stop speaking Whisper transcribes it together with your request. The utterance is
used only if the text starts with "hey santro" or something close (Santro, Sandro, Centro, "heysantro").
The middle of the name, n-t-r, must be heard with nothing in between, so "santa" and "phone battery"
don't pass, and neither do everyday words with the same letters ("calendar", "sandra", "country").
"Central" does pass, because that is how Whisper often writes the name.
Otherwise it is dropped (`voice.wake_rejected` in `voice.jsonl`) and nothing reaches the core. Saying
only "Hey Santro" makes Santro wait for the request. The check is off for the `hey_jarvis` fallback and
can be turned off with `verify_wake = false` in the voice config. Cost: a false wake still shows
"listening" for a moment and costs one transcription, and a real request carries about a second of
extra audio into Whisper.

#### Measuring it on your voice

```bash
uv run --extra voice python -m voice wakephrase --attempts 10
```

Stop Santro first (`Get-Process pythonw | Stop-Process`), because only one program can hold the
microphone. For each attempt, press Enter and say "hey santro, what time is it". It prints the
model's best score against your threshold, what Whisper heard (add `--prompt` to try Whisper with a "Hey Santro." hint; it is off in normal use because it made Whisper drop the name), and whether the phrase check
accepts it. The summary tells apart a miss (raise `[voice] sensitivity`) from a dropped wake (the
model fired but Whisper did not hear the phrase). Nothing is written to the logs.

## Privacy

- The voice process binds two random ports on `127.0.0.1` only, and every command must carry a
  random token the core generates per launch. It exits if the core dies.
- Models load from disk only (`local_files_only`); nothing is fetched while running.
- Audio is never written to disk. Transcripts become chat messages (as typed text would); logs hold
  timings and states, not your words.

## Licenses of the voice extra

Santro's code is MIT. Silero VAD (vendored model) is MIT. Kokoro weights are Apache-2.0.
openWakeWord's pre-trained models are CC BY-NC-SA 4.0 (personal, non-commercial use). espeak-ng,
phonemizer and piper-tts are GPL-3.0: fine for using Santro yourself; anyone redistributing a
bundled build must follow the GPL.

## Manual test on your PC (10 minutes)

Run with the core and Ollama up, in a quiet room, with the app open (or watch `logs/`).

1. `uv run python -m voice check` → all present. `uv run python -m voice devices` → your mic and
   speakers are listed; pick ids if the defaults are wrong.
2. Start Santro (`uv run santro`). The app's orb goes `idle` within ~10 s (`/health` →
   `voice.running=true`).
3. **Wake + question:** "Hey Jarvis … what time is it?" → orb `listening` → `thinking` →
   `speaking`; the answer is spoken. Repeat 5 times with different short questions ("what's on my
   calendar today", "open VS Code", "tell me a joke").
4. **Barge-in:** ask for a long story, then say "Hey Santro, stop" (or "Hey Jarvis, stop") while
   it talks → it gets quieter, then stops. Also let it finish a long answer without a word from
   you → it must not interrupt itself.
5. **Push-to-talk:** hold the talk button, speak, release → answered without the wake word.
6. **Approval by voice:** "Hey Jarvis, create a file called shopping.txt in my Documents that
   says buy milk" → "… Should I?" → "yes" (no wake word) → the file exists. Try again with another
   name and answer "no" → nothing is written.
7. **Mute:** mute in the app, say "Hey Jarvis" → nothing happens; unmute → works again.
8. **False triggers:** leave it running for 15 minutes with a podcast or TV playing; count
   unintended wakes in `logs/voice.jsonl` (`"event": "voice.wake"`). More than one or two → lower
   `[voice] sensitivity`.
9. **Latency:** `uv run python -m voice latency` prints each turn's **`voice_latency_ms`** (end of
   your speech → first audio) with its parts:

   ```
   time                   total    stt   core    tts  (ms)
   2026-11-24T18:02:11     1080    210    640    180
   …
   12 turns: p50 1050 ms, p90 1490 ms (turbo target ≈ 1000 ms)
   ```

   `stt` = final transcription, `core` = transcript → first sentence from the brain (routing +
   LLM time to first sentence), `tts` = synthesis of that sentence. Please send this table back;
   it tells us where to optimise.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `voice.available=false`, "Voice models missing" | `uv run python -m voice setup` |
| "Voice needs the voice extra" | `uv sync --extra voice` and restart |
| "Microphone stopped: … PortAudio" | Linux: install `libportaudio2`; check the device id |
| Wakes on TV / its own voice | lower `sensitivity`; `barge_in = false` stops it listening while it speaks |
| It doesn't stop when you talk over it | say the wake word: "hey santro, stop" |
| Slow first answer after start | models load on start (a few seconds); later turns are fast |
| Wrong language transcribed | the profile's whisper models are multilingual; speak a full sentence |
