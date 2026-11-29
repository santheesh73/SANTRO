# Command line and Telegram

Both are API clients of the running core, just like the app: they talk to
`http://127.0.0.1:7777/api/v1` with your token (`~/.santro/auth_token`, or `SANTRO_TOKEN`) and
follow the event stream. Start the core first (`uv run santro`).

## Command line

```bash
uv run santro chat                 # chat with streaming replies (/new, /exit; Ctrl+C stops a reply)
uv run santro ask "what's on my calendar today?"
uv run santro ask -q "volume to 30" # only the reply, no progress lines
uv run santro sessions             # recent conversations
uv run santro approvals            # what's waiting for you
uv run santro approvals approve apr_…   # or: deny apr_… --note "not now"
uv run santro kill                 # stop everything Santro is doing
uv run santro voice mute           # start | stop | mute | unmute
uv run santro brief morning        # run a brief now and print it
uv run santro status               # core, profile, models, voice, approvals, notifications
```

The same `santro` command also runs the core (`santro` / `santro serve`) and has `init`, `paths`,
`doctor` and `auth`. `santro --version` prints the core and contract versions.

**Approvals.** In `chat` and `ask`, a `write` approval asks `Approve? [y/N]` right there.
`dangerous` actions, and anything based on outside content (a web page, an email), can only be
approved in the app: the CLI says so and waits while you decide there, and the core refuses an
approval sent from the CLI anyway (contract §3). You can always deny from the CLI.

**Exit codes.** 0 on success, 1 if the run or request failed, 2 for a usage error, 3 if the core
isn't reachable.

**Settings.** `SANTRO_CORE_URL` (default `http://127.0.0.1:7777`; only loopback addresses are
accepted, so your token never leaves this PC), `SANTRO_TOKEN` (instead of the token file),
`SANTRO_HOME`.

## Telegram

The bot uses long polling (it connects out to Telegram; nothing listens for the internet) and
answers exactly one chat: yours.

1. In Telegram, message **@BotFather** → `/newbot` → pick a name. Copy the token it gives you.
2. Save it in your OS keyring (never in a file):
   ```bash
   uv run santro auth telegram
   ```
3. Start the bot while the core runs, then send your bot any message:
   ```bash
   uv run santro telegram
   ```
   It ignores you at first, and the bot's output shows a line like
   `telegram chat ignored … chat_id=123456789`. That number is your chat id.
4. Turn Telegram on with that id, in the app (Settings → Telegram) or in `~/.santro/santro.toml`:
   ```toml
   [telegram]
   enabled = true
   allowed_chat_id = 123456789
   ```
   The bot picks the change up immediately.

What it does:

- Your messages go to a **Telegram** conversation (you see it in the app too). The reply appears
  in one message that updates about once a second as it's written. `/new` starts a fresh
  conversation.
- `write` approvals come with **Approve** / **Deny** buttons. `dangerous` ones, and ones based on
  outside content, only get **Deny** and a note to approve them in the app. When an approval is
  decided anywhere, the Telegram message updates.
- Notifications the core routes to Telegram are forwarded: **high** priority always, **normal**
  only when the app isn't open and it's not quiet hours (see `docs/PROACTIVE.md`).
- Commands: `/status`, `/brief` (or `/brief evening`), `/kill`, `/mute`, `/unmute`, `/new`,
  `/help`.

Messages from any other chat are dropped without a reply. If you change phones or accounts, set
the new `allowed_chat_id`. To remove the token: delete `telegram_token` (service `santro`) from
your keyring.
