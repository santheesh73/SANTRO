# Voice Modes: inspection (Stage 1)

Inspected on `main` at d4f58fa (2026-12-06), after the male/female voices change (PR #4).

## 1. Build status

| Track | State |
|---|---|
| Core P0–P11 | All built and merged (phase reports in git history; `docs/integration/` holds the P11 check). |
| App C1–C11 | All built and merged. |
| Contract | **1.6.0** (`contracts/CHANGELOG.md`; 1.6.0 added `GET /voice/voices`). Voice Modes would be **1.7.0**. |
| Voice process (P7) | Exists: `core/voice/` is a separate process behind ZeroMQ (REQ/REP commands, PUB events), supervised by `santro/voice_bridge/client.py`. In daily use on Santheesh's PC (lite profile, Piper `en_GB-alan-medium`). |

## 2. TTS today

- **Engines** (`core/voice/tts.py`): `KokoroTTS` (turbo/balanced, 24 kHz, `kokoro-onnx`) and `PiperTTS` (lite, 22.05 kHz, `piper-tts`), plus `FakeTTS` for tests. Both implement `Synthesizer.synthesize(text) -> float32`.
  - Kokoro is called with a hard-coded `speed=1.0`. `kokoro-onnx` also accepts a style vector instead of a voice name, so **blending is possible**.
  - Piper has no speed today. `piper-tts` 1.8 accepts `SynthesisConfig(length_scale=…)`, which gives speed.
- **Choosing the voice:**
  - `models.tts` picks the engine and `models.tts_voice` the voice.
  - `voice_bridge/config.py::voice_config()` maps them into `VoiceConfig.tts_engine/tts_voice`.
  - Since PR #4, `VoiceServer._configure` rebuilds only the TTS when `(tts_engine, tts_voice)` changes.
  - The catalog `core/voice/voices.py` lists 6 Kokoro and 4 Piper voices, with gender and accent.
- **Sentence queue** (`voice/pipeline.py`):
  - The core streams sentences with `Speak{text, reply_id, final}`; `voice_bridge/sentences.py` splits the tokens and makes them speakable.
  - `_speak_loop` pops sentences from `_Reply.sentences`, synthesizes in a one-thread pool (`_synth`), and **prefetches the next sentence while the current one plays**.
  - It looks up `self.engines.tts` for every sentence.
- **Playback:** `voice/playback.py` plays float32 audio at the engine's rate, resampling to the device.
- **Barge-in:** `voice/bargein.py` plus `VoicePipeline._barge_in()`/`stop_speaking()`. The microphone keeps running while speaking, and VAD above `barge_in_threshold` stops playback and drops the queue.
- **Where effects fit:** between `_synth()`'s `synthesize` call and playback. Run them in the same TTS thread right after synthesis, so they overlap with the previous sentence's playback; only the **first** sentence's effects add to latency.
- **Latency:**
  - `voice.latency` log events (`voice_latency_ms`, `core_ms`, `tts_ms`) exist (`_log_latency`). `tests/voice/test_pipeline.py` checks them with fakes.
  - No numbers from the real PC are in the repo: the user's logs live in `C:\Users\SANTHEESH\.santro\logs`.

## 3. Persona today

- **Persona** (`brain/prompts/persona.md`, 10 lines): identity, a "calm, sharp, warm, lightly witty" voice, spoken and text reply length, *and the safety rules* (approval before writes, untrusted content is information). There is no separate safety prompt.
- **Prompt assembly** (`brain/context.py::build_messages`):
  - Order: system = persona (with profile facts and memories substituted) → `agent.md` tool rules (agent/cloud routes) → the voice line "spoken aloud: plain sentences" → summary. Then history, then the user message.
  - Budget: `CONTEXT_BUDGET` is 3072 / 6144 / 8192 tokens (lite / balanced / turbo), estimated at about 4 characters per token. Memories are dropped while the system prompt is over 60% of the budget; history is trimmed oldest first.
  - **Name clash:** `context.py` already has `Mode = Literal["chitchat","agent","cloud"]` (the route mode).
- **Fast path** (`brain/fastpath.py`, 661 lines): about 60 regex rules map to an `Intent`.
  - Replies come from three places: fixed strings in the rules (e.g. `HELP_REPLY`), tool-result summaries in `brain.py`, and internal intents (`voice_gender` since PR #4).
  - There is no template layer yet.
- **Briefs** (`proactive/briefs/runner.py`): sections return `lines` plus `speakable`. `_greeting()` builds "Good morning, {name}. It's …", and `compose()` joins the speakable parts. The router speaks it unless it is quiet hours.
- **Telegram and CLI:** both are thin REST/WS clients (`interfaces/telegram_bot.py`, `cli.py`, `client.py`). They show the reply text the core produced, so per-mode wording comes for free once the brain applies it.

## 4. Settings and contract

- **`Settings`** (`api/schemas/models.py`): sections `user, profile, models, voice, cloud, quiet_hours, briefs, telegram, watchers, ingest, fs, shell`. There is no `modes` section.
- **Changing settings:**
  - `PATCH /settings` → `apply_settings_patch()` (PR #4) saves `santro.toml` and publishes `settings.updated`.
  - The voice bridge's `_on_settings` re-sends `Configure`.
  - `santro.example.toml` documents every key.
- **`hello`** carries `contract_version`, `server_version`, `voice` and `pending_approvals`. **`Health`** has `profile`, `models_loaded`, `voice` and others. **`MessageMeta`** has typed keys and allows extras.
- **Contract checks:** `scripts/check_contract.py` regenerates and compares `openapi.yaml`/`events.schema.json`. `test_contract_files.py` pins the CONTRACT.md checksum, and the contract tests run against both the mock and the core.

## 5. App

- **Settings:** a schema-driven form (`features/settings/fields.ts`, `SectionForm.tsx`, `SettingsPage.tsx`) plus `DesktopTab.tsx` for app-only preferences. Since PR #4 it has a `voice` field kind (a dropdown from `/voice/voices`).
- **Orb** (`features/orb/Orb.tsx`):
  - A 2D-canvas star ring in one hard-coded colour, `rgba(125,237,255,…)` (cyan).
  - Its state comes from `useVoice` (amplitude for listening/speaking, spin for thinking). It already honours `prefers-reduced-motion` and drops to 20 fps when idle.
  - The accent colour lives in `styles.css`.
- **Tray** (`src-tauri/src/desktop.rs`):
  - A static menu whose items emit `tray-action` to the web UI.
  - The icon colour and tooltip come from `TrayState` (voice state).
  - There are no submenus or radio items yet; Tauri 2 has `Submenu` and `CheckMenuItem`.
- **Hotkeys:**
  - `features/hotkeys/mapHotkey.ts` defines ptt, kill, toggleWindow and the command palette.
  - Bindings are **app preferences** (`usePrefs`, Tauri store), not core settings. Global registration goes through `tauri-plugin-global-shortcut`, with an in-window fallback.
- **Command palette:** `CommandDialog` in `App.tsx`, a list of navigation buttons. There are no actions yet.
- **Home:** `VoiceHome` (the `*` route) with the orb and captions.

## 6. Tests to extend

- **Voice:** `tests/voice/test_pipeline.py` (latency, barge-in, with fakes), `test_voices.py` (PR #4: catalog and live TTS swap), `test_models.py`, `test_server.py`.
- **Brain:** `tests/unit/test_fastpath.py` (CASES and NEGATIVES tables), `test_context*`, `tests/integration/test_brain.py`, and `test_core_runtime.py`, which since PR #4 has an end-to-end voice switch.
- **Contract:** `tests/contract/test_api_contract.py`, which runs against the mock and the core.
- **Evals:** `core/evals/run_evals.py` with `golden/` and `seed/` cases and `--fake`. It has no per-case settings yet, so running the safety and injection categories with each mode active needs a runner option.
- **App:** `tests/unit/*.test.ts` (vitest) and `tests/e2e/*.spec.ts` (Playwright, mock and real).

## 7. Integration map

| File | Change | Why |
|---|---|---|
| `contracts/CONTRACT.md`, `CHANGELOG.md`, `openapi.yaml`, `events.schema.json` | edit | Contract 1.7.0 (§4 of the spec, adjusted below). |
| `core/santro/api/schemas/{models,events,requests,common}.py` | edit | `VoiceModeInfo`, `ModeSettings`, `ModeChangedEvent`, `Health.active_mode`, `HelloData.active_mode`, `MessageMeta.mode`. |
| `core/santro/modes/{__init__,models,registry,manager}.py` | new | Registry (presets plus `~/.santro/modes/*.toml` overrides), manager (active mode, atomic switch, `mode.changed`). |
| `core/santro/modes/presets/{monster,light,normal,work}.toml` | new | The tuning lives here, not in code. |
| `core/santro/modes/lines.toml` | new | Confirmation lines and the per-mode fast-path and brief phrasing (one file instead of the spec's `fastpath_templates/`, see §9). |
| `core/santro/brain/prompts/modes/*.md` | new | Wording overlays. |
| `core/santro/brain/{context,brain,fastpath}.py` | edit | Overlay placement, run snapshot, switching intents, templated replies. |
| `core/santro/api/rest/modes.py`, `api/app` wiring, `santro/app.py` | new/edit | `/modes` endpoints; manager in `app.state`. |
| `core/santro/api/ws` (hello) and `rest/health.py` | edit | `active_mode`. |
| `core/santro/proactive/` (a rule job, brief greeting) | edit | Auto-switch rules; per-mode greeting. |
| `core/voice/{fx,earcons}.py` | new | Effects chain (pedalboard, optional); earcons generated in code. |
| `core/voice/{tts,ipc,pipeline,server}.py` | edit | Speed, Kokoro blend, `SetMode` command, switch at sentence boundaries, clear speech for approvals. |
| `core/voice/voices.py` | edit | Catalog additions (`am_onyx`, `am_fenrir`, `af_sky`, `af_nicole`). |
| `core/santro/voice_bridge/{client,config}.py` | edit | Send `SetMode` on `mode.changed` and at start; approvals marked as clear speech. |
| `core/santro/interfaces/{cli,telegram_bot}.py` | edit | `santro mode …`, `/mode`. |
| `core/pyproject.toml`, `uv.lock` | edit | `pedalboard` in the `voice` extra. |
| `scripts/mock_server.py`, `scripts/audition_modes.py` | edit/new | Mock endpoints and events; audition renderer. |
| `santro.example.toml` | edit | `[modes]` section. |
| `app/src/features/modes/*`, `Orb.tsx`, `styles.css`, `App.tsx` (palette), `SettingsPage`, `mapHotkey.ts`, `DesktopTab.tsx` | new/edit | Switcher, theming, palette actions, settings page, hotkeys. |
| `app/src-tauri/src/desktop.rs` | edit | "Mode ▸" submenu with radio items; mode in the tooltip. |
| `core/tests/modes/*`, `tests/voice/test_fx.py`, fast-path, contract and integration tests, app unit and e2e tests | new/edit | §6 of the spec. |
| `core/evals/seed/modes.yaml`, `run_evals.py` | new/edit | Mode cases; `--mode` option to run any category under a mode. |
| `docs/features/voice-modes/README.md`, `docs/VOICE.md`, `docs/ARCHITECTURE.md` (decisions) | new/edit | Docs. |

## 8. Risks

1. **Santheesh's PC is `lite` (Piper).**
   - Only Alan, Jenny, Ryan and Amy are available (once downloaded), and Piper has no deep or bright voice and no blending.
   - On lite, a mode's character comes mostly from **effects plus speed**: Monster = Alan pitched −3 st with low shelf and compression; Light = Jenny or Amy +1.5 st.
   - Kokoro voices (`am_onyx`, …) only apply on balanced/turbo, or if he switches the engine to Kokoro (it runs on CPU, slower than Piper).
   - Each preset therefore needs a **per-engine voice** (`kokoro_voice` and `piper_model`), and the registry picks one by engine.
2. **Latency:**
   - Pedalboard's `PitchShift` (Rubber Band) is the expensive stage, likely 10–60 ms for a 2–3 s sentence on a desktop CPU.
   - Running effects in the TTS thread hides this behind playback for every sentence except the first. The ≤ 50 ms per-turn budget is about the first sentence. Measure `fx_ms` and log p50/p95.
   - Normal mode runs the limiter only (or nothing).
3. **The prefetch versus "switch at the next sentence boundary":** the next sentence is already synthesized in the old voice while the current one plays. A switch must drop the prefetched audio and re-synthesize, or tag each synthesis with the mode it used and re-render on mismatch. That's a small change to `_speak_loop`.
4. **Audio artifacts:** pitch shifting by more than 3 semitones on 22 kHz Piper audio sounds metallic. Keep Monster at about −3, with drive ≤ 2 dB. The limiter is always on (peak ≤ −1 dBFS).
5. **Prompt budget on lite (3072 tokens):** an overlay of ≤ 200 tokens is about 6.5% of the budget. The persona plus tool rules already take about 600 tokens. Within budget, but memories get trimmed a little sooner.
6. **Licence:** `pedalboard` is **GPL-3.0**. The voice extra already includes GPL-3.0 code (`piper-tts`, espeak-ng, phonemizer; see `docs/VOICE.md`), so it sits on the same footing: fine for personal use; a redistributed bundle must follow the GPL. The core stays MIT and works without it, because effects are optional.
7. **Conflicts:**
   - The `Mode` name in `context.py` (route mode).
   - `GET /voices` duplicates `GET /voice/voices` from 1.6.0.
   - `models.tts_voice` and the PR #4 male/female commands overlap with per-mode voices.
   - Hotkeys are app preferences, not core settings.

## 9. Plan adjustments (existing patterns win)

| Spec | Proposed change | Reason |
|---|---|---|
| Contract "1.0.1 → 1.1.0" | **1.6.0 → 1.7.0**. | The current version is 1.6.0. |
| `GET /voices` | **Drop it; reuse `GET /voice/voices`** (1.6.0). Add `language` to `VoiceOption` and an `?engine=kokoro\|piper` query so the mode editor can list either engine. | One endpoint per concept; `VoiceOption` already has `gender` and `installed`. |
| `Settings.modes.hotkeys` | **Keep mode hotkeys in the app's preferences** (`mapHotkey.ts` bindings and `DesktopTab`), next to ptt and kill. `Settings.modes` holds `active`, `confirm_on_switch`, `earcons` and `auto_switch`. | Hotkeys are an app concern today and are never sent to the core. |
| `models.tts_voice` vs modes | **Normal mode's voice *is* `models.tts_voice`**, so existing installs keep their voice. The other modes take their voice from the preset or override, per engine. "Use a female voice" (PR #4) changes the **active** mode's voice: in Normal it edits `tts_voice`, otherwise it writes that mode's override. | No migration needed, and the PR #4 command keeps working in every mode. |
| `brain/fastpath_templates/<mode>.toml` and the earcons in `assets/earcons/*.wav` | Templates go into **`santro/modes/lines.toml`** (per-mode wording for confirmations, fast-path replies and the brief greeting), packaged with the core. **Earcons are generated in code** (`voice/earcons.py`, numpy, ≤ 400 ms), so no binary files. | Keeps all of a mode's wording in one place; no binary assets to package or scan. Neither is a deployment concern. |
| Prompt order "safety → persona → overlay" | The persona file *contains* the safety rules, so the order becomes **persona (identity plus safety) → mode overlay → tool rules (`agent.md`) → spoken-reply line → summary**, plus one closing line restating that the rules above win over style. Rename `context.Mode` to `Route`. | The tool and safety rules come after the overlay, so a style overlay can never override them. |
| Fast-path templates for every reply | Template the **fixed phrases** (opening apps, volume, time, help, confirmations, "can't do that") through one `say(key, mode, **vars)` helper. Tool-result summaries stay factual and unchanged. | Facts are identical across modes; only the framing changes. |
| `golden/modes.yaml` | **`core/evals/seed/modes.yaml`**, plus a `--mode` option in `run_evals.py`; CI keeps `--fake`. | `golden/` is the Codex-owned set; Claude Code's cases live in `seed/`. |
| Latency "on the user's profile" | Measured here with Piper and Kokoro on the container CPU. Santheesh then runs `scripts/audition_modes.py --bench` on his PC for his own p50/p95. | His PC isn't reachable from this session. |
| Run snapshot affects "the TTS voice of that run's reply" | Text style is snapshotted per run. **Audio follows the voice process's active mode**, switching at the next sentence boundary. | One active voice in the voice process; it matches §3.2's switch timing. |

Everything else (registry and overrides, manager, effects chain, `SetMode` IPC, switching phrases including Tanglish, app switcher, palette, settings page, orb theming, tray submenu, hotkeys, CLI, Telegram, auto-switch in the proactive scheduler, tests, evals) applies as written.
