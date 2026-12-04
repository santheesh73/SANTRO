# Santro desktop: manual QA checklist

Automated tests cover the UI against the mock (`pnpm e2e`) and the pure mappers (`pnpm test`,
`cargo test` in `src-tauri`). These checks need a real desktop session, because they depend on
the OS: tray, global shortcuts, native notifications, windows. Run them on **each OS** you ship to
(Windows 11, macOS, one Linux desktop), with the real core running (`uv run santro`) and the app
started with `pnpm tauri dev` (or a `pnpm tauri build` binary).

Write the date, OS and result next to each item.

## Whole app (mock first, then the real core)

- [ ] Start the core, connect from the app, and confirm contract/version details on Home.
- [ ] Run `POST /api/v1/mock/voice-cycle` (mock) or say "Hey Santro" (real core); the orb follows
      listening, thinking, speaking, idle.
- [ ] Send normal, slow (then cancel) and failing chat prompts; check the live run state and the
      streamed reply.
- [ ] Create, rename, delete and page through sessions and message history.
- [ ] Markdown code blocks render as text, and Copy copies only the code.
- [ ] Memory: create, edit, search, page and delete facts; `memory.updated` keeps the view in sync.
- [ ] Settings: save and reload every section, including watcher lists, quiet hours, cloud opt-in;
      toggle a tool and check its tier and untrusted-output marker.
- [ ] Approvals: approve and deny a `write`; a `dangerous` one shows the app-only warning; expiry
      updates the queue and the global prompt.
- [ ] Activity: filter, open an action's details, use the kill switch from the button.
- [ ] Onboarding: profile, hardware summary, microphone check and wake phrase check.
- [ ] Before a release: `pnpm typecheck`, `pnpm lint`, `pnpm test`, `pnpm build`, `pnpm e2e`, and
      this whole list against the real core.

## Desktop shell (needs a desktop session; `pnpm tauri dev` or a built binary)

### Startup

- [ ] The app opens connected ("Core online"), with no token typed in.
- [ ] Launch it a second time: no second window; the first one comes to the front.
- [ ] Move and resize the window, quit from the tray, start again: same size and position.
- [ ] Close the window (×): it hides; Santro stays in the tray. **Quit** in the tray menu exits.

### Tray

- [ ] The tray icon is a grey dot with voice off, cyan when idle, green while listening, violet
      while thinking, blue while speaking, red when muted. The tooltip says the same.
- [ ] Left-click the icon: shows or hides the window.
- [ ] **Show / Hide Santro** toggles the window.
- [ ] **Push-to-talk**: the first click starts listening (orb + icon turn green); the second stops,
      and Santro answers.
- [ ] **Mute / Unmute** toggles; the orb shows the mic-off icon, the tray icon turns red.
- [ ] **Run morning brief**: a brief notification arrives within a minute (spoken if voice runs).
- [ ] **Kill** during a long reply ("write me a long story"): the reply stops at once.
- [ ] **Mini orb** shows the small window; again hides it.

### Global hotkeys (Windows/Linux: Ctrl+Alt…; macOS: ⌘⌥…)

With another app focused (e.g. a browser):

- [ ] Hold **Ctrl+Alt+Space**, speak, release: Santro hears you and replies. Releasing Ctrl or
      Alt first also stops listening.
- [ ] **Ctrl+Alt+K** stops a running reply.
- [ ] **Ctrl+Alt+S** shows Santro; pressed again while it's in front, hides it.
- [ ] Settings → Desktop: rebind Kill to Ctrl+Alt+J and save. Ctrl+Alt+J now kills; Ctrl+Alt+K
      does nothing. Restart the app: Ctrl+Alt+J still works. **Reset to defaults**.
- [ ] Bind something another app already uses: Settings → Desktop says it's taken.

### Notifications

Turn on Settings → Desktop → **Desktop notifications** first (the OS may ask for permission).

- [ ] With Santro in front, a normal notification (e.g. `/brief` in Telegram, or a watcher) shows a
      toast in the app, no system popup.
- [ ] With Santro hidden or another app in front: a system notification appears.
- [ ] A high-priority one (a failed CI run with the watcher on) shows a system popup **with sound**,
      even with Santro in front, and an orange-edged toast.
- [ ] Click a system notification: Santro comes to the front on Notifications with that item
      highlighted and marked read.
- [ ] Turn desktop notifications off: no more system popups; toasts still show.

### Mini orb

- [ ] It stays above other windows, has no title bar, and can be dragged by its background.
- [ ] Say "Hey Santro, what time is it": the state line follows (Listening… → Thinking… → Speaking),
      your words appear in italics, then the reply.
- [ ] If the run fails (stop Ollama, ask something), it shows "⚠" and the reason.
- [ ] Double-click the orb, or the ⤢ button: the main window opens. × hides the mini orb.

### Autostart

- [ ] Settings → Desktop → **Start Santro when I log in** is off on a fresh install.
- [ ] Turn it on, log out and in: Santro starts (in the tray). Turn it off: it doesn't.

### Accessibility (spot checks)

- [ ] Every tray and window action above can be done from the keyboard inside the app.
- [ ] Recording a hotkey: Tab to the shortcut, Enter, press the keys; Esc cancels.
