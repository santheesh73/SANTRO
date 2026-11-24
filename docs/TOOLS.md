# Writing a Santro tool server

Tools are how Santro acts on your PC. Each **tool server** is a small Python program that speaks
[MCP](https://modelcontextprotocol.io) over stdio. The core starts it as a subprocess, lists its
tools, and calls them through the **Tool Gateway**. The gateway enforces tiers, approvals, the
trust layer, timeouts and the audit log. A server never asks for approval itself.

The contract for servers is **contract §6**. This page is the hands-on version.

## 1. A complete server

`core/santro/tools/servers/<name>_server.py`. The file name is discovered automatically. The
full working example is `core/santro/tools/examples/bookmarks_server.py`.

```python
from pydantic import BaseModel, Field

from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer

server = ToolServer("bookmarks")            # tools become bookmarks.<function>


class Bookmark(BaseModel):
    title: str
    url: str


@server.tool(tier=Tier.READ, description="Find saved bookmarks, optionally only those with a tag.")
async def find(ctx: ToolContext, tag: str | None = None, limit: int = Field(20, ge=1, le=100)) -> list[Bookmark]:
    ...


@server.tool(tier=Tier.SAFE, description="Save a bookmark (a title and a URL) for later.")
async def add(ctx: ToolContext, title: str, url: str) -> Bookmark:
    if not url.startswith(("http://", "https://")):
        raise ToolError("invalid_args", "url must start with http:// or https://")
    ...


if __name__ == "__main__":
    server.run()
```

Rules:

| Rule | Why |
|---|---|
| `async def`, first parameter `ctx: ToolContext`, `snake_case` verb names | The full name is `<server>.<function>` (e.g. `bookmarks.add`). |
| Typed parameters (`Field(...)` constraints work) and a typed return value | The input JSON Schema shown to the LLM and validated by the gateway is generated from them. |
| `description`: one sentence, written for the LLM, saying what the tool does and when to use it | The model picks tools by these descriptions. |
| **Honest tier**: `READ` (no side effects), `SAFE` (local, reversible), `WRITE` (persistent or external), `DANGEROUS` (destructive, code execution, irreversible) | `write` needs approval (voice or app); `dangerous` needs approval **in the app only**. |
| `untrusted_output=True` when the result contains outside content (web pages, emails, files outside `SANTRO_HOME`) | The gateway delimits it in the prompt and taints the run (see §4). |
| `raise ToolError(code, message)` for anticipated failures. Codes: `not_found`, `invalid_args`, `permission`, `unavailable`, `timeout`, `internal` | The message reaches the model and the user. Any other exception is reported as `internal`, without its text. |
| `timeout_s=` on the decorator if 30 s isn't right | The call is cancelled at the timeout and reported as `timeout`. |
| OS-specific code only in `servers/_os/{windows,macos,linux}.py`; pick one with `santro.tools.servers._os.current()` | Cross-platform (kickoff §1). |
| Never `print()`: stdout carries the MCP protocol. Use `ctx.log` | `ctx.log` writes JSON to `SANTRO_HOME/logs/`. |

> Naming a tool `list` (as in the contract's example) shadows the builtin inside your module.
> Either pick another verb (`find`, `search`) or write `builtins.list[...]` in annotations.

## 2. `ToolContext`

| Attribute | What |
|---|---|
| `ctx.settings` | The user's current `Settings` (read-only; re-read automatically when `santro.toml` changes). Respect `settings.fs.allowed_roots`, `settings.shell.allowlist`, etc. |
| `ctx.home` | `SANTRO_HOME` (a `Path`). Keep your data under it. |
| `ctx.log` | structlog logger. Never log secrets or full email bodies. |
| `ctx.http` | Shared `httpx.AsyncClient` (30 s timeout, follows redirects). |

## 3. Test it

Call your functions directly, with real argument validation and no MCP or subprocess
(`core/tests/tools/test_<name>_server.py`):

```python
from santro.tools.servers.bookmarks_server import server

async def test_add(tmp_path):
    client = server.testing_client(home=tmp_path)
    saved = await client.call("add", title="Santro", url="https://example.com")
    assert saved.title == "Santro"
    with pytest.raises(ToolError) as excinfo:
        await client.call("add", title="x", url="ftp://x")
    assert excinfo.value.code == "invalid_args"
```

```bash
cd core && uv run pytest tests/tools -k bookmarks
```

Run it for real, the way the core does:

```bash
uv run python -m santro.tools.examples.bookmarks_server     # speaks MCP on stdin/stdout
```

## 4. What the gateway does with your tools

```
LLM tool call ─► validate args (JSON Schema) ─► resolve tier ─► taint check ─► Action (audit)
   ─► tier ≥ write?  ─► Approval ─► wait (app / voice / Telegram, by rule) ─► approved?
   ─► invoke over MCP (timeout) ─► result ─► untrusted_output? wrap in <untrusted …> + taint run
```

- **Approvals.** `write`: app, voice "yes" or Telegram. `dangerous`: app only. Anything of
  untrusted origin: app only. Pending approvals expire after 5 minutes, when the run ends,
  on `/kill` and on restart.
- **Trust layer.** Once a tool with `untrusted_output` has returned, the run is tainted. After
  that, a call is `untrusted_origin` (and at least `write`) when its arguments derive from the
  untrusted text, or when it has side effects at all. Read and safe calls with unrelated
  arguments keep running without asking.
- **Supervision.** The registry restarts a crashed server with exponential backoff (1 s → 60 s)
  and pings it every 30 s. A crash mid-call fails that action with `unavailable`; the run
  continues.
- **Toggles.** The user can disable any tool (`PATCH /tools/{name}`). Disabled tools are not
  shown to the LLM.

## 5. Built-in servers (P5)

| Tool | Tier | Untrusted output | Notes |
|---|---|---|---|
| `fs.search` | read | | Name substring or glob (`*.pdf`); `content=true` also searches text files. |
| `fs.read` | read | ✓ | Text, Markdown, code, PDF, DOCX; 10 MB limit; binary files refused. |
| `fs.list` | read | | No `path` lists the allowed roots. |
| `fs.write` | write | | Refuses to overwrite unless `overwrite=true`. |
| `fs.move` | write | | Never overwrites; an allowed root itself can't be moved. |
| `fs.delete` | dangerous | | Moves to `~/.santro/trash` (recoverable). |
| `shell.run` | dangerous | ✓ | `argv` list, no shell; program from `[shell] allowlist`; `cwd` inside the roots. |
| `browser.open` | safe | | http(s) only. |
| `browser.read_page` | read | ✓ | Visible text and up to 30 links. |
| `browser.search` | read | ✓ | DuckDuckGo HTML by default (`SANTRO_SEARCH_URL`). |
| `browser.click` / `browser.fill` | safe | | By visible text, label, placeholder or CSS selector. |
| `browser.submit` | write | | Sends data to the website. |
| `browser.screenshot` | read | | Saved under `~/.santro/browser/screenshots`. |
| `github.repos` / `github.ci_status` | read | | Your repositories; latest Actions runs. |
| `github.issues` / `github.pulls` / `github.ci_logs` | read | ✓ | Issues, PRs, failed-job log tails. |
| `github.comment` / `github.create_issue` | write | | Posts as you. |
| `google.search_email` / `google.read_email` / `google.list_events` | read | ✓ | Gmail and Calendar. |
| `google.draft_email` | safe | | Saved in Drafts, nothing sent. |
| `google.send_email` / `google.create_event` | write | | Reaches other people. |

Everything the `fs` and `shell` servers touch must be inside `[fs] allowed_roots`:

```toml
[fs]
allowed_roots = ["~/Documents", "~/Desktop", "~/Downloads"]

[shell]
allowlist = ["git", "python", "uv", "node", "npm", "pnpm"]
```

GitHub and Google need `santro auth github` / `santro auth google` first; see
`docs/INTEGRATIONS.md`. Tokens are read from the keyring with `santro.config.secrets`, never from
settings. The browser needs Chromium once: `uv run playwright install chromium` (or set
`SANTRO_BROWSER_EXECUTABLE` to an installed Chrome). Its cookies and logins persist in
`~/.santro/browser/profile`.
