# Santro security model

Santro runs on your PC, as your user, and can open apps, read files, run commands and send email.
This page explains what keeps that safe, and where the limits are.

## What Santro protects against

| Threat | Protection |
|---|---|
| Other devices on your network | The core binds to `127.0.0.1` only (contract §0); nothing listens on other interfaces. |
| Web pages using DNS rebinding (their own domain pointed at `127.0.0.1`) | The core answers only `Host: 127.0.0.1`, `localhost` or `[::1]`; anything else is refused before auth (D145). Every response also carries `nosniff`, `no-store`, `X-Frame-Options: DENY` and `no-referrer`. |
| Other programs on the PC calling the API | Every endpoint except `/health` needs the token in `SANTRO_HOME/auth_token`: 32 random bytes, `chmod 600`, compared in constant time. The WebSocket closes with `4401` on a bad token. Every rejected attempt is logged as `auth.rejected` (path and method, never the token), so `logs/santro.log` shows if something keeps trying. |
| Other accounts on the same PC | On Windows, `.santro` in your user folder is private to you (the profile's permissions). `santro doctor`'s **privacy** check warns if Everyone, Users or Authenticated Users can open it, which happens if you move it to another drive such as `D:\`, and prints the `icacls` command that fixes it. On macOS/Linux a new home is `chmod 700`. |
| The token leaking into logs | Every log record, Santro's and other libraries' (uvicorn logs the WebSocket URL), has `token=…` masked before it reaches the console or `logs/santro.log`; secret-looking fields are masked too, and exception output never includes local variables (D139, D141). If a token was ever exposed, delete `SANTRO_HOME/auth_token` and restart: the core creates a new one, and the app and CLI read it from the file. |
| Web pages in your browser calling the API | CORS allows only the app's origins (`tauri://localhost`, `http://tauri.localhost`, `http://localhost:1420`), and the token is still required. |
| The model doing something you didn't ask for | The model never touches the OS. Every action goes through the Tool Gateway: per-tool tiers, approvals, an audit log (`/actions`) and a kill switch (`POST /kill`, under 500 ms). |
| Prompt injection (a web page, email, file or issue telling Santro what to do) | Tools that return outside content are marked `untrusted_output`, and their results are wrapped in `<untrusted>` tags that the prompts say never to obey. Once a run has read untrusted content, these need approval in the app (the trust layer): every action with side effects, every action whose arguments come from that content, and every web address, search or form value that isn't in your own request. The last one matters because an address can carry private text away. What such a run answered is not remembered for later chats, only what you asked. |
| Approving a dangerous action by accident from your phone or by voice | `dangerous` actions, and anything based on external content, can be approved **only in the app**, never by voice or Telegram. |
| Secrets leaking | Tokens and OAuth credentials live in the OS keyring (`santro auth …`), never in files or settings. Logs redact secret-looking keys and shorten email bodies and prompts. Keys, card numbers and passwords that Santro recognises ("my wifi password is …") are removed from everything it remembers for later (facts, past conversations, summaries). The chat itself is kept as you typed it, on this PC: delete the chat if you pasted a password into it. |
| Data leaving the PC | No telemetry. LiteLLM is forced offline and tokenizers ship with Santro (D30, D48). The only outbound connections are the ones you enable: Ollama (local), GitHub/Google once connected, Gemini only if you turn cloud on, web pages the browser tool opens, and model downloads during setup. |
| A plug-in misbehaving | Watchers and brief sections may call **read-tier** tools only. Each tool server is a separate process; a crash fails that call and the server restarts. |
| Vulnerable dependencies or a committed secret | CI's `security` workflow runs on every push and weekly: `pip-audit`, `pnpm audit` and `cargo audit` against the locked versions, and `detect-secrets` over every file (D148). |
| Losing data to a bad update | `santro.db` is backed up on every start, before migrations (`backups/`, last 5). |

## Tiers

| Tier | Meaning | Approval |
|---|---|---|
| `read` | Looks, changes nothing (list files, read email, CI status) | none, except as below |
| `safe` | Changes something harmless and reversible (open an app, set the volume, draft an email) | none, unless Santro has read outside content and the action copies from it or sends out something you didn't say (`read` too) |
| `write` | Changes your data or talks to people (write a file, send an email, comment on GitHub) | app, voice or Telegram |
| `dangerous` | Can destroy data or run code (delete files, `shell.run`) | **app only** |

## Limits of the built-in tools

- **`fs`:** works only inside `[fs] allowed_roots`. Paths are resolved, including symlinks,
  before the check, and deleted files go to `SANTRO_HOME/trash`.
- **`shell`:** runs only programs in `[shell] allowlist`, with no shell. Arguments are passed as a
  list, there's a timeout, and the whole process tree is killed on cancel.
- **`browser`:** uses its own profile in `SANTRO_HOME/browser` and opens `http(s)` URLs only.
  Page text is untrusted. It opens pages, follows links and fills in fields; pressing a button or
  sending a form is `write`. A link is followed by loading its address, so no script on the page
  runs for the click.
- **`apps`:** opens apps by name only. Paths and links are refused, and a name can't bring
  arguments along.

## What Santro does not protect against

- **Malware running as your user.** It can read `auth_token` and call the API, read the keyring
  the same way Santro does, and edit `santro.toml`. Keep the PC itself secure.
- **Approving something you didn't read.** The approval card shows the tool, its arguments and
  why Santro wants to run it. Read it, especially when it says the action is based on external
  content.
- **Allowed roots and allowlists that are too broad.** `allowed_roots = ["~"]`, or adding
  `powershell`/`bash` to the shell allowlist, widens what an approved action can do.
- **Someone else at your PC or near the microphone.** Voice approves `write` actions ("yes"),
  and anyone signed in to your Windows account can use the app. Lock the PC when you leave
  (Win+L), set `[voice] ptt_only = true` in shared rooms, and keep the Telegram app locked.
- **A stolen laptop.** `santro.db`, notes and memories are plain files. Turn on BitLocker
  (Windows) or FileVault (macOS) so the disk is encrypted at rest.
- **Cloud mode.** With `[cloud] enabled = true`, planning and long-context prompts go to Gemini.
  It's off by default.

## Your checklist

1. `uv run santro doctor`: every line ok (fix any **privacy** warning first).
2. Keep `[fs] allowed_roots` and the `[shell] allowlist` small. Never add `powershell`, `cmd`
   or `bash` to the allowlist.
3. Telegram: set `[telegram] allowed_chat_id` to your own chat only.
4. Lock the PC when you step away; turn on BitLocker.
5. If the token was ever exposed (a screenshot, a pasted log), delete `SANTRO_HOME/auth_token`
   and restart the core.

## Reporting a problem

Please open a private security advisory on the GitHub repository (Security → Advisories) rather
than a public issue.
