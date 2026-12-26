# Ignition and UI redesign: inspection (Stage 1)

Inspected on `main` at `01d2cef` (2026-12-26). No feature code was written in this stage; the only
additions are this report, the screenshots in [`before/`](before/) and the script that takes them
(`app/tests/shots/`, `pnpm shots`).

**All timings and memory figures were measured in a 4-core Linux container, not on the owner's PC.**
Use them to compare parts with each other. §2.4 has the commands for the real numbers.

## 0. What matters most

1. **The boot sequence can't be shown today.** The API answers only after the whole startup has
   finished, so no client can see progress. The API has to come up first, and ignition has to run
   as a task after it (§2.2).
2. **"Model warm" would be a lie today.** Nothing in Santro loads the model into Ollama before the
   first question. The current warm-up only imports a Python library (§2.2).
3. **Standby needs a different process layout.** Today's core plus tool servers use about 1.2 GB.
   Without LiteLLM and the tool servers the core is 234 MB, and capture + VAD + wake word is about
   125 MB: roughly 360 MB, so the 400 MB target is reachable but tight (§2.3).
4. **The wake word in standby needs a decision** (§6, risk 1). The trained "hey santro" model is
   only usable because Whisper checks every hit, and standby is defined as running without Whisper.
5. **The UI is generic in a consistent way.** One box recipe appears in 32 CSS rules, 24 font sizes
   are in use, and the hero ignores the light theme. The accessibility basics are sound, with one
   serious exception: "Approve" is hard to read in the light theme (§4.2, A).

## 1. Build status

| Track | State |
|---|---|
| Core P0–P11 | Built and merged. |
| App C1–C11 | Built and merged. |
| Contract | **1.10.0**. This feature would be **1.11.0** (minor, additive). |
| Voice process (P7) | Built: `core/voice/`, a separate process behind ZeroMQ, supervised by `santro/voice_bridge/client.py`. In daily use on the owner's PC (`lite`, Piper, Whisper `base`, own `hey_santro` model). |
| Voice modes | Built (contract 1.7.0): Normal, Monster, Light, Work, each with `accent` and a three-colour `orb_palette`. |
| Clap, standby, boot events | Nothing exists yet. |

## 2. Startup today

### 2.1 Core: the order

`santro/__main__.py::_serve` imports `santro.app`, claims port 7777 (`service.claim_port`: the
socket accepts connections at once, but nobody answers yet), then uvicorn runs
`app.py::create_app.lifespan`. Requests are answered only when the lifespan has finished.

| # | Step | First run | Second run |
|---|---|---|---|
| 1 | `import santro.app` | not recorded | 1 589 ms |
| 2 | Logging, token, settings | 0.8 ms | 1.1 ms |
| 3 | Database backup | 0.2 ms | 3.8 ms |
| 4 | Open database, run migrations | 107 ms | 10.9 ms |
| 5 | Memory start | < 1 ms | 0.1 ms |
| 6 | Tool servers: spawn, don't wait | < 1 ms | < 1 ms |
| 7 | LangGraph checkpointer (mostly its import) | 7 890 ms | 1 860 ms |
| 8 | Voice: spawn, don't wait | 0.1 ms | < 1 ms |
| 9 | Recover interrupted runs | 638 ms | 895 ms |
| 10 | Proactive engine | 425 ms | 1 160 ms |
| | **Lifespan total** | **10.5 s** | **4.7 s** |
| | **API answers** (from process start) | not recorded | **6.4 s** |
| | LiteLLM import (background thread) | 15.2 s | 7.3 s |
| | All 9 tool servers ready (from process start) | 13.6 s | 6.6 s |

The first run had cold disk caches, which is what a login looks like. Steps 7, 9 and 10 look slow
mainly because the LiteLLM import competes with them for the CPU: with the scripted model and no
tool servers the same lifespan takes **1.36 s**, and the API answers after **3.0 s**.

### 2.2 What this means for real boot progress

- **Nobody can listen during startup.** A `boot.progress` event published inside the lifespan
  reaches no client. The API must be up first (standby), with ignition as a task afterwards.
- **Late joiners see nothing.** The WebSocket replays nothing, so an app that connects half-way
  through an ignition would miss the earlier lines. The current boot state has to be readable
  (§7, change 1).
- **The model is never warmed.** `LLMClient.start_warm_up()` only imports LiteLLM. No request sets
  `keep_alive`, so Ollama's own default applies and the model is unloaded after a few idle minutes.
  A warm-up has to send the same `num_ctx` as a chat (`brain/llm.py`), or Ollama may load the model
  a second time for the first question.
- **Tool servers and voice start in the background.** Their real "ready" moments already exist as
  log events (`tools.server_ready`, `voice.started`, `stt.loaded`), so those boot lines can be real.

### 2.3 Memory and idle CPU

| Process | Memory (PSS) | Idle CPU (one core) |
|---|---|---|
| Core, as it runs today | 415 MB | 0.2–0.3 % |
| 9 tool servers | 788 MB (about 87 MB each) | ≤ 0.1 % each |
| **Core without LiteLLM and tool servers** | **234 MB** | 0.3 % |

The voice process, step by step (unique memory):

| Loaded so far | Memory | CPU per 32 ms of audio |
|---|---|---|
| Python, numpy, ZeroMQ | 51 MB | |
| + Silero VAD | 84 MB | 0.15 ms = **0.5 %** of a core |
| + wake word | 118 MB (125 MB after a minute of audio) | 1.87 ms = **5.9 %** of a core |
| + faster-whisper library, no model | 148 MB | |
| + Kokoro voice (turbo/balanced only; `lite` uses Piper) | 563 MB (610 MB after one sentence) | |

- **Memory:** 234 + 125 ≈ **360 MB**, under the 400 MB target with little to spare. It holds only if
  standby never imports LiteLLM, starts a tool server, or loads Whisper or a voice.
- **CPU:** the wake-word model alone is over the 3 % target here. A Ryzen 7 is faster than this
  container, but the wake word should only run when there is sound (§7, change 4).
- **Not included:** the hidden app window. WebView2 is a set of processes of its own and can only be
  measured on Windows. It should be reported as a separate line.
- **Room to go lower:** the core uses 127 MB after its imports and 234 MB after its startup, so more
  of that startup can move into ignition.
- **Not measured, Ollama's model load.** There is no Ollama here. It is probably the longest real
  boot stage and decides whether the 2.5–6 s storyboard or the "charging" loop is the normal case.
- **Not measured, Whisper's memory.** Its model host is blocked in this container. Its load time on
  the owner's PC is known from the logs: **0.55–1.4 s** for `base`. Transcribing a phrase took
  mostly **1–3 s** there.

### 2.4 Measuring on the owner's PC

Startup events of the last start, with their times:

```powershell
Select-String -Path $HOME\.santro\logs\santro.log -Pattern '"settings.loaded"|"db.ready"|"tools.server_ready"|"voice.started"|"core.started"' | Select-Object -Last 14 | ForEach-Object { $e = $_.Line | ConvertFrom-Json; "$($e.timestamp)  $($e.event)  $($e.server)" }
```

Memory of every Santro process:

```powershell
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Select-Object ProcessId, @{n='MB';e={[int]($_.WorkingSetSize/1MB)}}, CommandLine | Format-Table -Wrap
```

How long the model takes to load (unload it, then ask for one word with Santro's own window size):

```powershell
ollama stop qwen3:4b-instruct
```

```powershell
$r = Invoke-RestMethod http://127.0.0.1:11434/api/generate -Method Post -ContentType 'application/json' -Body '{"model":"qwen3:4b-instruct","prompt":"hi","stream":false,"options":{"num_ctx":8192,"num_predict":1}}'; "Model load: {0:N1} s" -f ($r.load_duration/1e9)
```

### 2.5 App: how it starts

- `src-tauri/src/main.rs`: a second start focuses the running app (single-instance plugin).
- `tauri.conf.json`: `main` (1160×820, `visible: true`) and `mini` (230×250, frameless, always on
  top, hidden). Closing `main` hides it to the tray (`desktop.rs::on_window_event`).
- The tray is built in `setup`. Its menu is native and can't be captured here. It reads: Show / Hide
  Santro · Push-to-talk (start / stop) · Mute / Unmute · Mode ▸ (Normal, Monster, Light, Work, Next
  mode) · Run morning brief · Mini orb · Kill: stop everything · Quit Santro.
- **There are two separate autostarts.** `santro service install` starts the *core* at login
  (`Santro.vbs` on Windows). Settings → Desktop starts the *app* at login. With both on, the app
  window would open at every login, because `main` is visible from the start.

## 3. Audio path today

```
MicCapture (16 kHz mono int16, 512 samples = 32 ms)       voice/capture.py
  → queue (200 frames ≈ 6 s, oldest dropped)
  → VoicePipeline.on_frame                                 voice/pipeline.py
       muted / disabled → frame dropped
       speaking         → wake word only (_watch_for_interrupt)
       idle             → keep 2.5 s of audio, run the wake word
       listening        → Silero VAD, segmenter, live transcript
```

- **Where the clap detector goes:** at the top of `on_frame`, right after the muted/disabled check.
  It sees every frame of the one existing stream, so there is no second microphone stream. It cuts
  each 32 ms frame into about 10 ms pieces itself. 16 kHz audio reaches 8 kHz, which is enough for
  "energy spread above 1 kHz".
- **VAD isn't running when it is needed.** The clap rule "reject while VAD reports speech" assumes a
  speech value for every frame, but VAD only runs while listening. It must also run while idle and
  while speaking. That costs 0.5 % of a core.
- **Muted means muted.** While muted, frames are dropped, so a clap does nothing. That is right for
  privacy and should be stated in the settings.
- **The engines load together.** `voice/server.py::build_engines` loads VAD, wake word, Whisper and
  the voice in one step on `Configure`, and `_check_models` refuses to start if any model is
  missing. Standby needs two steps: ears first, Whisper and voice at ignition.
- **The wake phrase is checked by Whisper** (`voice/wakecheck.py`) on the last 2.5 s of audio.

## 4. UI audit

56 screens and states × 2 themes = 112 screenshots, taken against the mock server at 2× scale:
[`before/dark/`](before/dark/) and [`before/light/`](before/light/). Pages are captured at full
height up to 2 400 px, which cuts only `settings-tools`. `cd app && pnpm shots` takes them again and
will produce the "after" set.

### 4.1 Slop found

Everything is styled in one file, `app/src/styles.css` (2 505 lines, 191 classes), so the component
column names the file that renders the markup.

| # | Pattern | Where it shows | Component |
|---|---|---|---|
| 1 | **Cyan neon.** Cyan on near-black navy is the default "AI assistant" look. It colours links, chips, badges, buttons, focus rings, the logo and the orb alike, so it signals nothing. | [home-idle](before/dark/home-idle.webp), [activity](before/dark/activity.webp) | `App.tsx`, all pages |
| 2 | **Glow and glass orb.** Three stacked glows, a radial-gradient "glass" ball, two rings, a dashed ring, 24 ticks and 112 drifting dots. It is a film prop, and idle, listening, thinking and speaking are nearly indistinguishable in a still. | [home-listening](before/dark/home-listening.webp), [home-thinking](before/dark/home-thinking.webp), [home-speaking](before/dark/home-speaking.webp) | `features/orb/Orb.tsx` |
| 3 | **Sci-fi grid** behind the orb (32 px blueprint lines, faded out). | [home-disabled](before/dark/home-disabled.webp) | `App.tsx` (`.voice-card::before`) |
| 4 | **The hero ignores the light theme.** `.voice-card` hard-codes navy, so light mode has a black slab in the middle of the page. | [light home-idle](before/light/home-idle.webp) | `App.tsx` (`.voice-card`) |
| 5 | **Stacked identical cards.** One recipe (1 px border, rounded corners, tinted fill) appears in 32 CSS rules, fields and buttons included. Home is four of these boxes in a column. | [home-idle](before/dark/home-idle.webp), [memory](before/dark/memory.webp), [notifications](before/dark/notifications.webp) | `App.tsx`, `MemoryPage.tsx`, `NotificationsPage.tsx` |
| 6 | **A card per checkbox.** Each tool gets its own box, a repeated "Enabled" label and a pill. The list runs past 2 400 px. | [settings-tools](before/light/settings-tools.webp) | `features/settings/SettingsPage.tsx` |
| 7 | **Boxes inside boxes.** Approval → preview → warning; onboarding dialog → step card → button; chat frame → list → item. | [approvals-waiting](before/dark/approvals-waiting.webp), [onboarding-3-voice](before/dark/onboarding-3-voice.webp) | `ApprovalsPage.tsx`, `Onboarding.tsx`, `ChatPage.tsx` |
| 8 | **Stat tiles nobody needs.** Core version, contract, profile, mode and health sit under the hero. There are five items in a four-column grid, so "Core health" falls onto a row of its own. | [home-idle](before/dark/home-idle.webp) | `App.tsx` (`.status-strip`) |
| 9 | **An icon on everything.** 48 different icons at 9 sizes: every nav item, every mode, every onboarding step, a robot and a person beside each message, a waveform next to the word "Voice". | [chat-reply](before/dark/chat-reply.webp), [onboarding-1-pc](before/dark/onboarding-1-pc.webp) | `App.tsx`, `ChatPage.tsx`, `ModeSwitcher`, `Onboarding.tsx` |
| 10 | **Pills for plain words.** `succeeded`, `Semantic`, `Low`, `write`, `Agent`, `Idle` are all outlined chips. In Activity the green pills outshout the one failure. | [activity](before/dark/activity.webp), [memory](before/dark/memory.webp) | `ActivityPage.tsx`, `MemoryPage.tsx`, `NotificationsPage.tsx` |
| 11 | **Competing accents.** Cyan is the app accent and also Normal's mode colour. In Monster the orb and chip are red while buttons and links stay cyan. The mode chips always show four colours at once, and Monster's red is the colour of danger. | [home-mode-monster](before/dark/home-mode-monster.webp), [home-mode-light](before/dark/home-mode-light.webp) | `features/modes/`, `core/santro/modes/presets/*.toml` |
| 12 | **Six unrelated tray colours** for six states, including a violet used nowhere else. | tray (native) | `src-tauri/src/desktop.rs` |
| 13 | **Template type.** Inter plus Space Grotesk, 24 font sizes, 8 weights. "Set up Santro" is the size of the labels below it and falls back to a system font, because the stylesheet asks for "Space Grotesk" while the loaded font is "Space Grotesk Variable". | [onboarding-2-you](before/light/onboarding-2-you.webp) | `Onboarding.tsx`, `styles.css` |
| 14 | **Tracked capitals above a heading** ("FIRST RUN") and as labels in the run panel. | [onboarding-3-voice](before/dark/onboarding-3-voice.webp), [chat-reply](before/dark/chat-reply.webp) | `Onboarding.tsx:463`, `ChatPage.tsx` |
| 15 | **Motion that says nothing.** The orb pulses every 5 s and its dots drift for ever, also when nothing is happening. | [home-idle](before/dark/home-idle.webp) and every other Home state | `styles.css` (`orb-pulse`), `Orb.tsx` |
| 16 | **Filler copy.** "Local workspace" with a broadcast icon on every page; "What can I help with?"; "Configure Santro Core and its tools."; a page title that repeats the selected nav item. | every page | `App.tsx:360`, page headers |
| 17 | **The same fact twice or more.** Offline is shown by the top-bar pill, the orb title, the "Disabled" badge and a callout, and Home's mode by the chips and a tile. | [offline](before/dark/offline.webp) | `App.tsx` |
| 18 | **Centred layout by default.** The hero, its title and its caption are centred, and so are Chat's empty state and "Skip setup", which has a row of its own. | [home-idle](before/dark/home-idle.webp), [chat-empty](before/dark/chat-empty.webp) | `App.tsx`, `ChatPage.tsx`, `Onboarding.tsx` |

Not found, to be fair: gradient text, emoji, ✨, fake charts, placeholder numbers, marketing slogans,
parallax, glassmorphism on ordinary panels.

### 4.2 Plain defects the screenshots showed

These aren't matters of taste. The redesign should fix each one.

| # | Defect | Screenshot |
|---|---|---|
| A | **"Approve" is hard to read in the light theme:** dark brown on brown, contrast 2.45:1 where 4.5:1 is the minimum. White on the red "Delete" button is 3.9:1 in both themes. Both colours are hard-coded, not tokens. | [light approvals-waiting](before/light/approvals-waiting.webp), [memory-delete](before/light/memory-delete.webp) |
| B | **A notification hides the result of the kill switch.** Both messages use the same corner, and the notification lies on top. The capture script has to wait for one to go before it can show the other. | [notification-toast](before/dark/notification-toast.webp), [kill-result](before/dark/kill-result.webp) |
| C | When a run fails, the conversation shows nothing: "please fail" simply gets no answer. The reason is only in the side panel, in 10 px text. | [chat-failed](before/dark/chat-failed.webp) |
| D | Editing a memory puts the text field on top of the card's label and date. | [memory-edit](before/dark/memory-edit.webp) |
| E | The small orb in onboarding is broken: the ball and its rings aren't concentric. | [onboarding-3-voice](before/dark/onboarding-3-voice.webp) |
| F | Onboarding's text fields have no visible border or background until focused; "UTC" looks like a label. | [onboarding-2-you](before/light/onboarding-2-you.webp) |
| G | In Chat, Rename and Delete float above the conversation list, attached to nothing. | [chat-reply](before/dark/chat-reply.webp) |
| H | The conversation header and list say "0 messages" with three messages on screen: the open conversation isn't refreshed after a run. | [chat-reply](before/dark/chat-reply.webp) |
| I | The run panel says "Live" with a lit dot after the run has finished, and its dot touches the word. | [chat-reply](before/dark/chat-reply.webp) |
| J | A hovered settings tab looks the same as the selected one apart from a 2 px line. | [settings-tools](before/light/settings-tools.webp) |
| K | "Stop all" and "Approve" are set in larger text than the buttons beside them, because they inherit the body size. | [approvals-waiting](before/dark/approvals-waiting.webp) |
| L | In the Cloud notice, "off by default" splits into columns in the middle of the sentence. | [settings-cloud](before/light/settings-cloud.webp) |
| M | "Run setup again" touches the page description, and the connection card is narrower than the content below it. | [settings-you](before/dark/settings-you.webp) |
| N | Today's rows show only a time and older rows a date and time, so the column doesn't line up. | [activity](before/dark/activity.webp) |
| O | The caption always says "Hey Santro", even while Santro still listens for "hey jarvis". | [home-idle](before/dark/home-idle.webp) |

### 4.3 Tokens and how consistently they are used

| Kind | Defined | Actually used |
|---|---|---|
| Colours | 14 custom properties per theme | **57 distinct hex values**; 34 of them outside the token block, plus 22 `color-mix()` |
| Font sizes | none | **24 distinct**, from 9 px, in px, rem and em mixed. Most used: 13 px ×20, 12 px ×11, 10 px ×9 |
| Weights | none | 8, including 550, 560, 620 and 650 |
| Families | none | 3 fonts, 2 references that don't resolve (`"Space Grotesk"`, `--font-mono`) |
| Radii | none | **13 distinct** in 63 uses |
| Shadows | none | 7, each used once; 3 are orb glows |
| Spacing | none | **46 distinct values**, 37 off the 4 pt grid (197 of 308 uses) |
| Gradients | – | 12 |
| Endless animations | – | `orb-pulse` (always), `orb-spin` (while thinking) |
| Component library | `components/ui`: Dialog, ConfirmDialog, Skeleton | Buttons, inputs, badges, tabs and tables are CSS classes, not components |

### 4.4 What is sound and should stay

- **Contrast of the tokens.** Every text token passes AA on all three surfaces in both themes (lowest: dark
  `danger` 6.3:1, light `accent` 5.4:1). The failures in §4.2 come from colours written outside the
  tokens, which the contrast test and the lint rule will catch. Hairlines are 1.24:1, which is fine for decoration but not
  as the only edge of a control.
- **Behaviour.** Radix dialogs with focus traps, live regions, a skip link,
  `MotionConfig reducedMotion="user"`, and an orb that idles at 20 fps and 3.5 % of a core (D136).
- **Structure.** Stores, queries, routes and E2E tests that select by role and label.
- **Approvals.** The amber edge and the typed previews are the one place where colour means
  something.

## 5. Integration map

| Area | Files | Why |
|---|---|---|
| Contract 1.11.0 | `contracts/*`, `api/schemas/`, `scripts/mock_server.py`, `check_contract.py` output, checksum test, `pnpm gen:types` | Power, boot, clap and wake types; `POST /mock/ignite` |
| Power states | new `core/santro/power/` (state machine, ignition task, idle timer); `app.py`, `services.py`, new `api/rest/power.py`, `health.py`, `ws.py` | Standby first, ignition as a task |
| Real model warm-up | `brain/llm.py` | Load with the chat's `num_ctx`, set `keep_alive`, unload on standby |
| Lazy starts | `tools/registry.py`, `proactive/engine.py`, `app.py::_open_checkpointer` | Nothing heavy in standby; briefs still fire |
| Greeting | new composer beside `proactive/briefs/runner.py::_greeting`; `modes/lines.toml` | Mode-aware line from facts the core already has |
| Voice | new `voice/clap.py`; `pipeline.py`, `server.py`, `ipc.py`; `voice_bridge/{client,config}.py` | Tap in `on_frame`, engines in two steps |
| Calibration | new `api/rest/clap.py`, new `scripts/clap_bench.py`, `core/tests/voice/` | Recordings only in `~/.santro/calibration/` |
| Design system | new `docs/DESIGN.md`, new `app/src/styles/tokens.css`, `components/ui/*`, lint rule and contrast test | Replaces `styles.css` step by step |
| Orb and Ignition | `features/orb/`, new `features/ignition/`, new `scripts/record_ignition.py`, `src-tauri/{tauri.conf.json,src/desktop.rs}` | Window, hand-off, start hidden |
| Screens | `App.tsx`, `features/*` | Presentation only |
| Commands | `cli.py`, `interfaces/telegram_bot.py`, `brain/fastpath.py`, tray menu | `ignite`, `sleep` |

## 6. Risks

1. **Wake word in standby (needs the owner's decision).** The trained model gave 95–227 false wakes
   per hour in the training tests, and only the Whisper check makes it usable. Standby is specified
   without Whisper. The options:
   - **A. Load Whisper on demand (recommended).** When the model fires, load Whisper, check the
     phrase, and only then ignite. Unload it after two idle minutes. In a quiet room standby stays
     small. With talk or a TV in the room the model fires often, so Whisper stays loaded and keeps
     checking, and A costs the same as B. "Hey Santro" from standby takes about 2–4 s until
     something appears (load plus transcription, from the logs on the owner's PC).
   - **B. Keep Whisper loaded in standby.** Saves the 0.55–1.4 s load every time. Whether it fits in
     400 MB is unknown until it is measured on the PC.
   - **C. Clap only in standby.** Lightest and most predictable, but "Hey Santro" stops working there.

   A double clap doesn't depend on any of this. It answers after the 0.4 s of quiet that the pattern
   needs.
2. **Claps through real hardware.** Laptop microphone arrays often apply noise suppression that
   softens exactly this kind of sound. The numbers from synthetic claps prove little until the
   calibration has run on the owner's PC.
3. **Santro hearing itself.** On open speakers, a hard consonant or the boot sound could look like a
   clap. The detector needs a short deaf time around Santro's own sounds, as the wake word has.
4. **Work that arrives in standby.** Telegram messages, `santro ask` and chat messages need the model
   or a tool server, and scheduled briefs need tool servers. The spec doesn't say what happens (§7,
   change 2).
5. **Sound without a click.** WebView2 may refuse to play audio until the user has interacted with
   the page. This must be tested on Windows. The fallback is to play the boot sounds from the voice
   process, which has no such rule.
6. **Custom intro clip.** The app can't read `~/.santro/boot/`: the content policy allows only the
   app's own files, and the token may not go in a media URL. It needs a narrow Tauri asset scope for
   that one folder.
7. **A full rewrite of the stylesheet** can break screens nobody looks at. The 112 "before" images
   and the existing E2E tests are the safety net.
8. **Two autostarts** could give two behaviours at login (§7, change 5).

## 7. Plan adjustments

| # | Spec | Proposed change | Reason |
|---|---|---|---|
| 1 | Boot events only | Add the current boot (all stages so far) to the WebSocket's `hello` | The WebSocket doesn't replay, so an app opened by the ignition would miss the first lines. `hello` needs the token; `/health` doesn't, so fact counts and model names must not go there |
| 2 | Undefined | Work that needs the model or a tool ignites Santro quietly: no window, no sound, no greeting. Answers that need neither (time, date, mode switch) work in standby. A scheduled brief starts only the tool servers it reads from (calendar, email, GitHub and so on) and stops them afterwards; it doesn't use the model | A Telegram message must not open a full-screen window at home. Many quick commands ("pause the music") need a tool server, and standby has none |
| 3 | `keep_alive: 0` in standby | Also set `keep_alive` to the idle-sleep time while online | Otherwise Ollama unloads the model long before Santro sleeps, and "online" isn't true |
| 4 | Wake word always on in standby | Run it only when there is sound, feeding it the last 2 s first | 5.9 % of a core drops to about 0.5 % in a quiet room; the target is 3 % |
| 5 | "Autostart setting" | One switch, `boot.autostart_standby`, that installs the core's login entry; the app gets a `--hidden` start | Two switches that must agree will not agree |
| 6 | Reuse the orb's WebGL | Build Ignition on the 2D canvas the orb already uses, and move to WebGL only if it misses 60 fps | The orb isn't WebGL today; a 3D library is a large dependency for one five-second scene |
| 7 | "shadcn primitives" | Create the small set of components (button, input, select, tabs, badge, table, tooltip) instead of restyling | They don't exist; `components/ui` has three files |
| 8 | Kill switch: hold 600 ms | Only for the on-screen button. The hotkey, the tray and "stop" by voice stay instant | An emergency stop with a delay is worse than an accidental stop |
| 9 | Mode signal colours; red only for kill and errors | Monster's signal moves from red to ember orange, chosen in `DESIGN.md` | With red, Monster's focus ring and primary button look like danger |
| 10 | Remove "Core version / Contract" tiles | Move them to Settings and to the bottom status line's tooltip | Useful for support, not for every day |
| 11 | 400 ms of quiet after the second clap; claps up to 700 ms apart | With triple clap on, wait `max_gap_ms` (700 ms) before accepting a double | A third clap after 400–700 ms would arrive when the double has already fired |

Nothing here blocks Stage 2. Risk 1 has to be settled before Stage 4.
