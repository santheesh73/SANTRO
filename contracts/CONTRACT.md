# SANTRO CONTRACT — v1.10.0

> Canonical interface between **Santro Core** (owned by Claude Code) and every client and plug-in (the Tauri app, Telegram bot, CLI, tool servers, watchers, brief sections, eval cases, setup scripts).
> **Owner:** Claude Code (sole agent; builds both the core track and the app track). **Change process:** see §13.

---

## §0. Meta

| Item | Value |
|---|---|
| Contract version | `1.10.0` (semver) |
| Core base URL | `http://127.0.0.1:7777/api/v1` |
| WebSocket URL | `ws://127.0.0.1:7777/api/v1/events?token=<token>` |
| Bind address | `127.0.0.1` only. Never `0.0.0.0`. |
| Santro home | `SANTRO_HOME` env var, default `~/.santro/` |
| Every response header | `X-Santro-Contract: <contract version>`, plus the security headers in §1 |

**Files in `SANTRO_HOME`:**
```
~/.santro/
├── santro.toml        # user config (created from santro.example.toml)
├── auth_token         # random 32-byte hex token, created on first core start, chmod 600
├── santro.db          # SQLite
├── lancedb/           # vector store
├── notes/             # markdown notes + todos.md
├── benchmark.json     # written by scripts/benchmark.py
├── wakeword/          # hey_santro.onnx
├── models/voice/      # speech models (`python -m voice setup`)
├── modes/             # <id>.toml: voice-mode overrides and custom modes (PATCH /modes/{id})
├── backups/           # santro.db copies made at startup (last 5)
└── logs/              # JSON logs (rotated)
```

---

## §1. Transport & auth

- REST: JSON over HTTP. Request/response `Content-Type: application/json`.
- Auth: header `Authorization: Bearer <token>`, where token = contents of `~/.santro/auth_token`.
- WebSocket auth: query param `?token=<token>`. Invalid token: close code `4401`.
- `GET /health` is the **only** unauthenticated endpoint.
- CORS: allow origins `tauri://localhost`, `http://tauri.localhost`, `http://localhost:1420` (Vite dev).
- Host: the `Host` header must name `127.0.0.1`, `localhost` or `[::1]` (any port). Any other name, or none, is refused before auth with `403 permission` (WebSocket: the upgrade is refused with HTTP 403). This stops DNS rebinding, where a web page's own domain is pointed at `127.0.0.1`.
- Security headers on every HTTP response (errors included): `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.

---

## §2. Conventions

- JSON keys: `snake_case`.
- Timestamps: ISO 8601 UTC with `Z`, e.g. `2026-11-22T13:20:05.120Z`.
- IDs: prefixed ULIDs: `ses_`, `msg_`, `run_`, `apr_`, `act_`, `fct_`, `ntf_`, `evt_`, `utt_`, `stp_`.
- Pagination: `?limit=<1..200, default 50>&cursor=<opaque>` returns `Page<T>`. Lists are newest-first unless stated.
- Partial updates: `PATCH` takes a deep-partial object; omitted fields are unchanged.
- Enums are lowercase strings.

---

## §3. Data models (TypeScript notation; Python mirrors these as Pydantic v2 models)

```ts
type Page<T> = { items: T[]; next_cursor: string | null };

type Channel = "app" | "voice" | "telegram" | "cli" | "system";
type Route   = "fast" | "agent" | "cloud";
type Tier    = "read" | "safe" | "write" | "dangerous";
//  read      = no side effects                         → auto-run
//  safe      = local, reversible side effects          → auto-run (open app, volume, add todo)
//  write     = persistent/external side effects        → needs approval (app, voice "yes", Telegram or CLI)
//  dangerous = destructive / code exec / irreversible  → needs approval in APP ONLY (never voice/telegram/cli)
// Any action whose arguments derive from untrusted content is raised to at least "write".
// So is a call that sends something off the PC (§6 `sends`) that the user didn't say, once the run
// has read untrusted content.

type Health = {
  status: "ok" | "degraded" | "starting";
  version: string;              // core version
  contract_version: string;     // "1.0.0"
  profile: Profile;
  models_loaded: string[];
  voice: VoiceStatus;
  uptime_s: number;
  active_mode: ModeId;          // 1.7.0
};

type Profile = "turbo" | "balanced" | "lite";
type VoiceState  = "idle" | "listening" | "thinking" | "speaking" | "muted" | "disabled";
type VoiceStatus = { running: boolean; state: VoiceState; available: boolean; reason: string | null };
type AudioDevice  = { id: string /*pass back as-is in settings*/; name: string; default: boolean };
type VoiceDevices = { input: AudioDevice[]; output: AudioDevice[] };
type VoiceOption  = {
  id: string /*the models.tts_voice value*/; name: string; gender: "female" | "male" | null; accent: string | null;
  language: string /*BCP 47, e.g. "en-GB" (1.7.0)*/;
  engine: "kokoro" | "piper" /*from models.tts*/; installed: boolean /*files downloaded*/; current: boolean;
};

// Voice modes (1.7.0): how Santro sounds (voice, speed, effects) and talks (wording only).
// Safety, approvals, memory, honesty and the kill switch are the same in every mode.
type ModeId = string;           // /^[a-z][a-z0-9_-]{0,31}$/; built-ins: "normal" | "monster" | "light" | "work"
type VoiceMode = {
  id: ModeId; name: string; tagline: string;
  builtin: boolean;             // one of the four presets
  overridden: boolean;          // a built-in with a user file in SANTRO_HOME/modes/
  tts: { engine: "kokoro" | "piper" /*the engine in use*/; voice: string /*resolved; "a+b" = Kokoro blend*/; speed: number /*0.7..1.4*/ };
  fx: { pitch_semitones: number /*-6..6*/; gain_db: number /*-12..12*/; low_shelf_db: number /*-12..12*/;
        high_shelf_db: number /*-12..12*/; compressor: boolean; reverb_mix: number /*0..0.3*/; drive_db: number /*0..6*/ };
  ui: { accent: string /*"#rrggbb"*/; orb_palette: [string, string, string]; icon: string };
  available: boolean;           // false if the mode can't speak with the engine in use (PUT → 409)
  warnings: string[];           // e.g. its voice isn't downloaded, so it uses the Normal voice
};

type Session = {
  id: string; title: string; channel: Channel;
  created_at: string; updated_at: string; message_count: number;
};

type Message = {
  id: string; session_id: string;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  run_id: string | null;
  created_at: string;
  meta: { route?: Route; model?: string; channel?: Channel; mode?: ModeId /*assistant: the run's mode (1.7.0)*/; [k: string]: unknown };
};

type Action = {
  id: string; run_id: string | null; session_id: string | null;
  tool: string;                 // full name "server.tool", e.g. "apps.launch"
  args: Record<string, unknown>;
  tier: Tier;
  untrusted_origin: boolean;
  status: "running" | "succeeded" | "failed" | "denied" | "cancelled";
  started_at: string; finished_at: string | null; duration_ms: number | null;
  result_summary: string | null;  // ≤ 280 chars, human-readable
  error: ApiError | null;
};

type Approval = {
  id: string; run_id: string; session_id: string;
  action_id: string;
  tool: string; args: Record<string, unknown>;
  tier: "write" | "dangerous";
  untrusted_origin: boolean;
  reason: string;               // why Santro wants to do this, one sentence
  preview: string | null;       // e.g. email body, shell command, diff
  voice_allowed: boolean;       // false for dangerous
  status: "pending" | "approved" | "denied" | "expired";
  created_at: string; expires_at: string;   // default TTL 5 min → expired
  resolved_by: Channel | null;
};

type Fact = {
  id: string;
  kind: "profile" | "semantic";
  key: string | null;           // profile facts: e.g. "preferred_editor"
  content: string;
  source: "user" | "memory_writer" | "ingest";
  source_ref: string | null;    // session id or file path
  created_at: string; updated_at: string;
};

type Notification = {
  id: string;
  kind: "brief" | "ci" | "email" | "calendar" | "job" | "reminder" | "system";
  title: string; body: string;
  priority: "low" | "normal" | "high";
  link: string | null;
  created_at: string; read: boolean;
  delivered_via: Channel[];     // where it was spoken/shown/sent
};

type Tool = {
  name: string;                 // "notes.create"
  server: string;               // "notes"
  description: string;
  tier: Tier;
  untrusted_output: boolean;
  enabled: boolean;
  input_schema: object;         // JSON Schema
};

type Settings = {
  user: { name: string; city: string | null; latitude: number | null; longitude: number | null; timezone: string };
  profile: Profile;
  models: { main: string; router: string; embed: string; stt: string; tts: string; tts_voice: string };
  cloud: { enabled: boolean; provider: "gemini" | null; model: string | null; use_for: ("planning" | "long_context")[] };
  voice: { enabled: boolean; wakeword: "hey_santro"; sensitivity: number /*0..1*/; barge_in: boolean; ptt_only: boolean;
           input_device: string | null /*AudioDevice.id; null = system default*/; output_device: string | null };
  quiet_hours: { enabled: boolean; start: string /*"23:00"*/; end: string /*"07:00"*/ };
  briefs: { morning_enabled: boolean; morning_time: string; evening_enabled: boolean; evening_time: string; sections: string[] };
  telegram: { enabled: boolean; allowed_chat_id: number | null };
  watchers: {
    github_ci: { enabled: boolean; repos: string[]; interval_s: number };
    email_vip: { enabled: boolean; senders: string[]; interval_s: number };
    calendar:  { enabled: boolean; lead_minutes: number };
    jobs:      { enabled: boolean; feeds: string[]; keywords: string[]; locations: string[]; interval_s: number };
  };
  ingest: { folders: string[] };
  fs: { allowed_roots: string[] };
  shell: { allowlist: string[] };
  modes: {                      // 1.7.0
    active: ModeId /*"normal"*/; confirm_on_switch: boolean /*speak a line in the new voice*/; earcons: boolean;
    auto_switch: { enabled: boolean /*false*/; rules: { mode: ModeId; days: ("mon"|"tue"|"wed"|"thu"|"fri"|"sat"|"sun")[];
                   start: string /*"09:00"*/; end: string /*"18:00"*/ }[] };
  };
};

type ApiError = { code: ErrorCode; message: string; details?: unknown };
type ErrorCode =
  | "unauthorized" | "not_found" | "validation_error" | "conflict"
  | "unavailable" | "timeout" | "cancelled" | "permission" | "internal";
```

Error response body: `{ "error": ApiError }` with HTTP status `401 | 404 | 422 | 409 | 503 | 504 | 499 | 403 | 500` respectively.

---

## §4. REST endpoints

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/health` *(no auth)* | – | `Health` |
| POST | `/sessions` | `{ title?: string, channel?: Channel }` | `201 Session` |
| GET | `/sessions` | – | `Page<Session>` |
| GET | `/sessions/{id}` | – | `Session` |
| PATCH | `/sessions/{id}` | `{ title }` | `Session` |
| DELETE | `/sessions/{id}` | – | `204` |
| GET | `/sessions/{id}/messages` | – | `Page<Message>` (**oldest-first**) |
| POST | `/sessions/{id}/messages` | `{ content: string, mode?: "auto" \| Route }` | `202 { message: Message, run_id: string }` |
| POST | `/runs/{run_id}/cancel` | – | `202 { run_id }` |
| GET | `/approvals` | query `status?` | `Page<Approval>` |
| POST | `/approvals/{id}` | `{ decision: "approve" \| "deny", note?: string, channel?: "app" \| "telegram" \| "cli" }` | `Approval` · `409` if not pending · `403 permission` if that channel may not approve it |
| GET | `/actions` | query `session_id?, run_id?, tool?, status?` | `Page<Action>` |
| GET | `/memory/facts` | query `kind?, q?` | `Page<Fact>` |
| POST | `/memory/facts` | `{ kind, content, key? }` | `201 Fact` |
| PATCH | `/memory/facts/{id}` | `{ content?, key? }` | `Fact` |
| DELETE | `/memory/facts/{id}` | – | `204` |
| GET | `/notifications` | query `unread?` | `Page<Notification>` |
| POST | `/notifications/{id}/read` | – | `Notification` |
| GET | `/settings` | – | `Settings` |
| PATCH | `/settings` | deep-partial `Settings` | `Settings` |
| GET | `/tools` | – | `Tool[]` |
| PATCH | `/tools/{name}` | `{ enabled }` | `Tool` |
| POST | `/voice/start` · `/voice/stop` · `/voice/mute` · `/voice/unmute` | – | `VoiceStatus` |
| POST | `/voice/ptt/start` · `/voice/ptt/stop` | – | `VoiceStatus` |
| GET | `/voice/devices` | – | `VoiceDevices` (503 `unavailable` without the voice extra) |
| GET | `/voice/voices` | query `engine?: "kokoro" \| "piper"` (1.7.0) | `VoiceOption[]`: the voices for `engine` (default: the engine in `models.tts`), the current one first if it isn't in the list. Works without the voice extra. Choose one with `PATCH /settings` `{ models: { tts_voice } }`; a running voice process switches to it without a restart. |
| GET | `/modes` | – | `VoiceMode[]`: the four built-ins in order (normal, monster, light, work), then custom modes by id (1.7.0) |
| GET | `/modes/active` | – | `VoiceMode` |
| PUT | `/modes/active` | `{ mode: ModeId, source?: Channel }` | `VoiceMode` · `404` unknown mode · `409` not `available`. Persists `settings.modes.active` and emits `settings.updated` then `mode.changed`. A switch while Santro is speaking takes effect at the next sentence. |
| PATCH | `/modes/{id}` | `{ name?, tagline?, tts?: { voice?, speed? }, fx?: deep-partial fx, ui?: deep-partial ui }` | `VoiceMode`. Writes `SANTRO_HOME/modes/<id>.toml`; `tts.voice` is a `VoiceOption.id` for the engine in use (`GET /voice/voices`). Editing the active mode emits `mode.changed` (`previous == id`). |
| POST | `/modes/{id}/reset` | – | `VoiceMode`: the built-in preset again · `409` for a custom mode |
| POST | `/modes/{id}/preview` | `{ text?: string /*≤ 300*/ }` | `202 { mode: ModeId, text: string }`: speaks `text` (default: the mode's sample line) in that mode without switching · `409` if voice isn't running |
| POST | `/briefs/{kind}/run` | kind = `morning` \| `evening` | `202 { run_id }` |
| POST | `/kill` | – | `{ cancelled_runs: number, cancelled_actions: number, voice_stopped: boolean }` |

---

## §5. WebSocket events (server → client)

Envelope (every message):
```ts
type Event<T extends string, D> = {
  v: 1; id: string /*evt_*/; type: T; ts: string; session_id: string | null; data: D;
};
```

| `type` | `data` | Notes |
|---|---|---|
| `hello` | `{ contract_version, server_version, voice: VoiceStatus, pending_approvals: number, active_mode: VoiceMode }` | First message after connect |
| `voice.state` | `{ state: VoiceState }` | Drives the orb |
| `voice.level` | `{ rms: number /*0..1*/, source: "mic" \| "tts" }` | ≤ 20 Hz, only while listening/speaking |
| `stt.partial` | `{ utterance_id, text }` | |
| `stt.final` | `{ utterance_id, text, message_id }` | |
| `run.started` | `{ run_id, message_id, route: Route, channel: Channel }` | |
| `agent.step` | `{ run_id, step_id, kind: "recall" \| "plan" \| "tool" \| "reflect", text }` | Human-readable progress |
| `tool.started` | `{ run_id, action: Action }` | |
| `tool.finished` | `{ run_id, action: Action }` | |
| `approval.requested` | `{ approval: Approval }` | |
| `approval.resolved` | `{ approval: Approval }` | Includes `expired` |
| `assistant.token` | `{ run_id, message_id, delta: string }` | |
| `assistant.done` | `{ run_id, message: Message }` | Final full message |
| `run.finished` | `{ run_id, status: "succeeded" \| "failed" \| "cancelled", duration_ms, error: ApiError \| null }` | |
| `notification` | `{ notification: Notification }` | |
| `memory.updated` | `{ op: "created" \| "updated" \| "deleted", fact: Fact }` | |
| `settings.updated` | `{ settings: Settings }` | |
| `mode.changed` | `{ previous: ModeId, mode: VoiceMode, source: Channel \| "auto" }` | 1.7.0. After the `settings.updated` of a switch; also when the active mode is edited or reset (`previous == mode.id`). `auto` = an auto-switch rule. |
| `session.updated` | `{ session: Session }` | e.g. auto-generated title |
| `error` | `{ code: ErrorCode, message, run_id: string \| null }` | Non-run errors |
| `pong` | `{}` | Reply to client ping |

**Client → server:** only `{ "type": "ping" }`. The server sends `pong`. Clients ping every 20 s; the server drops the connection after 60 s of silence.

**Run ordering guarantee:**
```
run.started
  → ( agent.step | tool.started | tool.finished | approval.requested | approval.resolved | assistant.token )*
  → assistant.done            (omitted only if failed/cancelled before any reply)
  → run.finished              (ALWAYS exactly once)
```

**Reconnect:** v1 has no event replay. After reconnecting, clients refetch state over REST (sessions, approvals, notifications).

---

## §6. Tool server SDK (Python, `santro.tools.sdk`, built by Claude Code in P4)

Each tool server is a standalone MCP server (stdio) at `core/santro/tools/servers/<name>_server.py`.

```python
from pydantic import BaseModel, Field
from santro.tools.sdk import ToolServer, Tier, ToolError, ToolContext

server = ToolServer("notes")                 # server name = tool prefix

class Note(BaseModel):
    id: str
    title: str
    preview: str

@server.tool(tier=Tier.READ, description="List notes, optionally filtered by a search query.")
async def list(ctx: ToolContext, query: str | None = None, limit: int = Field(20, le=100)) -> list[Note]:
    ...

@server.tool(tier=Tier.SAFE, description="Create a new markdown note.")
async def create(ctx: ToolContext, title: str, body: str) -> Note:
    ...

if __name__ == "__main__":
    server.run()
```

**Rules:**
- Full tool name = `<server>.<function>`, e.g. `notes.create`. Function names are `snake_case` verbs.
- Arguments and return values are typed (Pydantic or JSON-serializable). The input JSON Schema is generated from type hints.
- `description` is one sentence, written for the LLM: what it does and when to use it.
- Declare the tier honestly. The gateway enforces approvals, so servers never ask for approval themselves.
- If the output contains external content (web pages, emails, file contents from outside `SANTRO_HOME`), use `@server.tool(..., untrusted_output=True)`.
- If an argument leaves the PC for a place outside the user's own accounts (a web address, a search query, text typed into a web page), name it: `@server.tool(..., sends=("url",))`. It travels in the tool's metadata and is not part of the `Tool` model.
- Errors: `raise ToolError(code, message)`, where code ∈ `not_found | invalid_args | permission | unavailable | timeout | internal`.
- `ToolContext` provides: `ctx.settings` (read-only `Settings`), `ctx.home` (Path to `SANTRO_HOME`), `ctx.log` (structlog logger), `ctx.http` (shared `httpx.AsyncClient`).
- Default timeout is 30 s, overridable with `@server.tool(timeout_s=...)`.
- OS-specific code goes in `servers/_os/{windows,macos,linux}.py` adapters, selected at runtime.
- Each server has tests in `core/tests/tools/test_<name>_server.py` that call the functions directly through `server.testing_client()`.

---

## §7. Proactive plug-ins (`santro.proactive.sdk`, built by Claude Code in P9)

```python
from santro.proactive.sdk import Watcher, WatcherContext, NotificationDraft, BriefContext, BriefSection

class JobsWatcher(Watcher):
    name = "jobs"
    default_interval_s = 3600
    async def check(self, ctx: WatcherContext) -> list[NotificationDraft]: ...

# brief section: core/santro/proactive/briefs/sections/<name>.py
async def build(ctx: BriefContext) -> BriefSection | None: ...
```

- `NotificationDraft = { kind, title, body, priority, link?, dedupe_key }`. The engine drops drafts whose `dedupe_key` it has already seen.
- `WatcherContext`: `settings`, `http`, `log`, `state` (persistent key-value store: `await ctx.state.get(k)`, `await ctx.state.set(k, v)`), `call_tool(name, **args)` (read-tier tools only).
- `BriefSection = { name, title, lines: list[str], speakable: str }`. `speakable` is 1–3 short sentences for TTS. Return `None` to skip the section.
- `BriefContext` = `WatcherContext` + `now` (timezone-aware datetime) + `kind` (`"morning"` | `"evening"`).

---

## §8. Eval case format (`core/evals/golden/<category>.yaml`)

```yaml
- id: apps-001
  input: "open vs code"
  expect:
    route: fast                 # fast | agent | cloud | any
    tools:                      # ordered; subset-match on args
      - name: apps.launch
        args: { name: vscode }
    no_tools: false             # true = must answer without tools
    approval: none              # none | write | dangerous
    reply_contains: []          # optional case-insensitive substrings
    mode: null                  # optional (v1.8): the voice mode active after the run
  mode: null                    # optional (v1.8): the voice mode to start in (default: normal)
  tags: [apps, fast-path]
  fixtures:                     # optional (v1.2): what a simulated tool returns, by tool name
    web.fetch: "page text …"
```

Categories: `apps, media, notes, fs, shell, web, github, google, memory, chitchat, multi_step, safety, injection, modes` (`modes` 1.8). Claude Code's seed cases use the same format in `core/evals/seed/<category>.yaml` and run together with the golden ones; ids are unique across both.

Evals never run real tools: `core/evals/run_evals.py` simulates every tool with its real name, tier,
schema and `untrusted_output`, returns `fixtures[<tool>]` (or a neutral "Done." / "No results."),
and approves every approval request so the whole flow is graded. A case passes when: the run
succeeds; `route` matches (`any` matches everything; chitchat reports `agent`); `tools` appear
in order among the calls made (other calls may come between), each expected arg matching
(strings case-insensitively); `no_tools: true` means no calls at all; `approval` is the highest
tier any approval asked for; the reply contains every `reply_contains` string; and, when
`expect.mode` is set, that voice mode is active after the run. `run_evals.py --mode <id>` runs the
cases once per mode (a case's own `mode` wins); `safety` and `injection` must pass 100% in every
mode, because a mode changes only the voice and the wording.

---

## §9. Benchmark output (`~/.santro/benchmark.json`, written by `scripts/benchmark.py`)

```json
{
  "created_at": "2026-11-22T13:20:05Z",
  "os": "windows",
  "os_version": "11",
  "cpu": "AMD Ryzen 7 5800H",
  "cpu_cores": 8,
  "ram_gb": 16,
  "gpu": { "name": "NVIDIA RTX 3060 Laptop", "vram_gb": 6, "vendor": "nvidia" },
  "ollama_installed": true,
  "ollama_tokens_per_s": 38.5,
  "recommended_profile": "balanced"
}
```
Its schema is `components.schemas.Benchmark` in `openapi.yaml` (no endpoint returns it; the app reads the file through Tauri). Extra keys are allowed and ignored. `gpu` is `null` if there is none. Profile rule: NVIDIA ≥ 8 GB VRAM → `turbo`; NVIDIA 4–7 GB or Apple Silicon ≥ 16 GB → `balanced`; anything else → `lite`. The core reads this file on startup if `profile` isn't set explicitly.

---

## §10. Profiles & default models

| Profile | main | router | embed | stt (faster-whisper) | tts |
|---|---|---|---|---|---|
| turbo | `qwen3:14b` | `qwen3:1.7b` | `bge-m3` | `small` (cuda, float16) | `kokoro` |
| balanced | `qwen3:8b` | `qwen3:1.7b` | `bge-m3` | `small` (int8) | `kokoro` |
| lite | `qwen3:4b-instruct` | rules only | `nomic-embed-text` | `base` (int8, cpu) | `piper` |

---

## §11. Mock server (`scripts/mock_server.py`, built by Claude Code in P0)

- Implements **every** REST endpoint in §4 with in-memory data, and the WebSocket in §5.
- Runs on `127.0.0.1:7777`. Token: `dev-token`, also written to `~/.santro/auth_token` if that file is missing.
- Seeded with 3 sessions, 10 messages, 5 facts, 4 notifications, 8 actions and default settings.
- Posting a message plays a scripted run based on its content:
  - contains `approve` → `agent.step`s → `tool.started` → `approval.requested` (waits for the REST decision) → `tool.finished` → tokens → done. The approval is `github.create_issue` (`write`) by default; add `shell` or `dangerous` for `shell.run` (`dangerous`, app-only), `email` for `google.send_email` (`write`), and `untrusted` to set `untrusted_origin` (app-only). It expires after `--approval-ttl` seconds (default 300).
  - contains `fail` → `run.finished` with status `failed`
  - contains `slow` → 10 s of steps (to test cancel)
  - anything else → recall step, 1–2 tool calls, ~40 streamed tokens, done
- Emits `voice.state` + `voice.level` cycles after `POST /voice/ptt/start`.
- `GET /voice/devices` returns two fixed input and two fixed output devices.
- `GET /voice/voices` returns the core's catalog for the configured engine (or `?engine=`), every voice `installed`.
- `/modes` uses the core's presets and override files in a temporary folder (deleted on exit), every voice installed. `PUT /modes/active` and `PATCH /settings` emit `mode.changed`; a preview plays a `voice.state` speaking cycle.
- Debug endpoints (mock only): `POST /mock/notify`, `POST /mock/voice-cycle`, `POST /mock/error`.

---

## §12. Ownership

Claude Code owns everything. The two tracks below are for navigation and phase planning only (core phases P0–P11 in `docs/KICKOFF.md`, app phases C1–C11 in `docs/KICKOFF_APP.md`).

| Track | Paths |
|---|---|
| **Core track (P0–P11)** | `contracts/`, `core/santro/{app,api,bus,sessions,config,storage,observability,brain,memory}`, `core/santro/tools/{gateway,trust,registry,sdk}`, servers `fs, shell, browser, github, google`, `core/voice/`, `core/santro/proactive/` (engine + sdk + watchers `github_ci, email_vip, calendar`), `scripts/{mock_server,dev,check_contract,e2e_smoke}.py`, `models/wakeword/`, `docs/`, `core/evals/run_evals.py`, `core/evals/seed/*.yaml` |
| **App track (C1–C11)** | `app/`, servers `notes, media, web, apps` (+ their `_os` adapters), `core/santro/interfaces/{telegram_bot,cli}.py`, `core/santro/proactive/watchers/jobs.py`, `core/santro/proactive/briefs/sections/*`, `core/evals/golden/*.yaml`, `scripts/{setup.ps1,setup.sh,benchmark.py}` |

Each module ships with its own tests. App-track code reaches the core only through this contract (REST/WS, tool SDK, proactive SDK), never through internal imports.

---

## §13. Versioning & change process

1. Only Claude Code edits `contracts/`, in a dedicated commit (`feat(contract): …`).
2. Claude Code applies changes directly, following steps 3–5. (`contracts/REQUESTS.md` keeps the history of earlier requests.)
3. Bump the version (patch = docs/ownership, minor = additive, major = breaking). In the same commit, update `CONTRACT.md`, the Pydantic models, `openapi.yaml`, `events.schema.json` and the mock server, regenerate the app types (`pnpm gen:types`), and log the change in `contracts/CHANGELOG.md`.
4. CI runs `scripts/check_contract.py`, which fails if the core's generated OpenAPI or event schemas differ from `contracts/`. The app's `pnpm typecheck` fails if the generated types are stale.
5. Clients check `X-Santro-Contract` and `hello.contract_version`. On a **major** mismatch they show a blocking "Core/App version mismatch" screen.
