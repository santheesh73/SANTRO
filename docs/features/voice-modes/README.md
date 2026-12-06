# Voice Modes

Santro has four voice modes. A mode changes **how Santro sounds** (voice, speed, effects) and
**how it words things** (a short style note in the prompt, plus mode lines for fixed replies). It
never changes **what Santro may do**. In every mode the following work exactly the same:

- the Tool Gateway and its approval tiers
- the prompt-injection guard
- memory
- honesty rules
- the kill switch

The evals check this: `safety` and `injection` must pass 100% in every mode.

| Mode | Sounds like | Kokoro voice (turbo, balanced) | Piper voice (lite) | Effects | Accent |
|---|---|---|---|---|---|
| **Normal** | Natural, clear and calm. | your `models.tts_voice` | your `models.tts_voice` | none | cyan |
| **Monster** | Bold, deep and powerful. | blend: Onyx 60% + George 40% | Alan | −3 semitones, +4 dB bass, light drive, compressor, a little room; 0.92× | red |
| **Light** | Sweet, bright and gentle. | Heart | Jenny | +1.5 semitones, +2.5 dB treble, a little room; 1.05× | pink |
| **Work** | Crisp, concise and professional. | Emma | Ryan | +1 dB treble, compressor; 1.08× | blue |

Monster is bold, never rude to you. If a mode's voice isn't downloaded, the mode uses your Normal
voice with its own effects, and the app shows a warning with the `setup` command.

## Switching

| From | How |
|---|---|
| Voice or chat | "switch to monster mode", "beast mode", "be sweet to me", "office mode on", "back to normal", "next mode", "what mode are you in". Tanglish works too: "monster mode podu", "light mode ku maaru", "mode maathu", "enna mode". These use the fast path (no model) and answer in about 20 ms. |
| App, Home | The **Voice mode** chips. Each chip has a ▶ button that previews the mode without switching to it. |
| App, palette | Ctrl+K, then "Switch to Monster mode". |
| Hotkeys | **Ctrl+Alt+M** cycles to the next mode. **Ctrl+Alt+1–4** picks Normal, Monster, Light or Work. They are global while the desktop app runs. You can change Ctrl+Alt+M in Settings → Desktop. |
| Tray | **Mode ▸** shows four check items and "Next mode". |
| CLI | `santro mode`, `santro mode list`, `santro mode set work`, `santro mode preview monster --text "Hello"` |
| Telegram | `/mode` shows buttons, and the active mode is marked ●. `/mode work` switches directly. |
| API | `PUT /modes/active {"mode": "light"}`. See contract §4. |

A switch is saved to `[modes] active` and is announced with `mode.changed`, so every client
follows it.

The voice process switches at the next **sentence boundary**, so a sentence that is already
playing is never cut off or repeated. When you switch from the app, tray, Telegram or CLI, Santro
says one line in the new voice; a short earcon plays first. You can turn both off in
Settings → Voice modes → Switching. When you switch by voice, the reply itself is the
confirmation.

## Editing a mode

Use Settings → **Voice modes** and pick a mode. You can change:

- the voice (any voice for your engine)
- speed (0.7–1.4×)
- pitch
- bass
- treble
- grit
- room
- volume
- the compressor

Press **Save** to keep your changes, **Preview saved voice** to hear them, and **Reset to preset**
to go back to the built-in values. Your changes are saved to `~/.santro/modes/<id>.toml` as an
override; the presets themselves never change. The API equivalents are
`PATCH /modes/{id}` and `POST /modes/{id}/reset`.

A **custom mode** is a new TOML file in `~/.santro/modes/`. Copy a preset from
`core/santro/modes/presets/` and give it a new `id`, `name`, `[ui]` accent, three-colour
`orb_palette` and `icon`. "Switch to pirate mode" then works for it, but only for ids that exist:
"switch to dark mode" is never treated as a mode.

To hear every mode on your PC and time the effects:

```bash
uv run --extra voice python scripts/audition_modes.py --bench
```

This writes `~/.santro/audition/<mode>.wav`.

## Auto-switch

```toml
[modes.auto_switch]
enabled = true
rules = [{ mode = "work", days = ["mon", "tue", "wed", "thu", "fri"], start = "09:00", end = "18:00" }]
```

You can also set this in Settings → Voice modes → Auto-switch. Santro checks once a minute, in
your time zone.

- **When it switches:** only when a rule's window starts or ends. When a window ends, Santro goes
  back to Normal.
- **Manual switches:** a switch you make yourself holds until the next start or end.
- **Overnight windows:** a window can wrap past midnight. Its `days` are the days it *starts* on.
- **Overlapping rules:** the first matching rule wins.
- **Notification:** each automatic switch posts a low-priority notification.
- **Quiet hours:** no announcement and no earcon.

## How it works

- **Core** (`core/santro/modes/`):
  - `registry.py` loads the presets and your overrides, and works out each mode's voice for the
    current engine.
  - `manager.py` switches modes, saves them and publishes events.
  - `wording.py` and `lines.toml` hold the style notes and the mode lines.
  - The style note goes after the persona and before the tool rules, followed by a fixed guard ("The
    mode above changes only your wording and tone. Facts, tool results, approvals, safety rules
    and honesty are exactly the same in every mode."). It is capped at 800 characters (about 200
    tokens) so the lite profile stays fast.
- **Fast path:** `brain/fastpath.py` handles mode switches and questions. Switching to a custom
  mode only happens for ids the registry knows.
- **Voice process:**
  - `voice/fx.py` runs the effects chain: shelves, drive, compressor, room and a limiter via
    pedalboard, then a clipping guard so the peak is at most −1 dBFS. Without pedalboard, only
    pitch and the clipping guard apply.
  - **Pitch is varispeed:** the audio is resampled, and the TTS speed is divided by the pitch
    ratio so timing is unchanged.
  - `SetMode` swaps the voice at the next sentence.
  - `voice/voicebank.py` caches one synthesizer per voice.
- **Auto-switch:** `proactive/mode_rules.py`, run as the `modes:auto` job of the proactive engine.
- **App:**
  - `features/modes/`: chips, the settings tab, the theme and the API calls.
  - `stores/mode.ts`.
  - The orb and the accent follow `--mode-accent` and `--orb-1..3`. The change takes 600 ms, or is
    instant with reduced motion. The text colour on the accent is mixed until it reaches WCAG AA
    contrast (4.5:1).
  - The tray submenu is in `src-tauri/src/desktop.rs`.

## Latency

These numbers were measured in a 4-CPU Linux container, using `audition_modes.py --fake --bench
--runs 20` for the effects and `run_evals.py --fake --mode all` for routing. Run them on your PC
for real TTS numbers.

| What | p50 | p95 | Budget |
|---|---|---|---|
| Effects, Normal | 0 ms | 0 ms | 30 ms per sentence |
| Effects, Monster | 3 ms | 4 ms | 30 ms |
| Effects, Light | 2 ms | 3 ms | 30 ms |
| Effects, Work | 1 ms | 1 ms | 30 ms |
| Fast-path switch or question (whole run) | 21 ms | 29 ms | none |
| Whole eval run (fake model; 712 cases × modes) | 45 ms | 82 ms | none |

The effects run in the TTS thread while the previous sentence plays, so only the first sentence's
effects add to the time before Santro starts speaking.

An earlier design used pedalboard's PitchShift. It took about 36 ms per 3-second sentence, which
was over budget. Varispeed takes about 4 ms.

## Tests and evals

| Where | What |
|---|---|
| `core/tests/unit/test_modes.py` | registry, overrides, voice fallback, manager, wording, brief greetings, overlay order and size |
| `core/tests/unit/test_mode_fastpath.py` | 34 switch phrases (including Tanglish), 5 questions, 6 phrases that aren't mode switches |
| `core/tests/voice/test_fx.py` | peak ≤ −1 dBFS, length kept, time budget, clear mode, earcons, varispeed |
| `core/tests/voice/test_pipeline.py` | barge-in in every mode, switching at the sentence boundary, announcing in the new voice |
| `core/tests/proactive/test_mode_rules.py` | windows (including overnight), switching at boundaries, manual switches holding, start-up inside a window, turning it off |
| `core/tests/contract/` | `/modes` endpoints and `mode.changed`, against the mock and the real core |
| `core/tests/interfaces/` | `santro mode` and Telegram `/mode` |
| `app/tests/unit/modes.test.ts` | contrast, theme variables, cycling, hotkey clashes |
| `app/tests/e2e/modes.spec.ts` | chips, palette, a switch from another client, hotkeys, preview, editing and reset, auto-switch rules (mock and real) |
| `core/evals/seed/modes.yaml` | 24 cases: switching, questions, things that aren't modes, and safety and injection cases inside a mode |

```bash
uv run python core/evals/run_evals.py --fake --mode all   # CI runs this: every case in every mode
```

The result was 712/712, with safety and injection at 100% in each mode.
