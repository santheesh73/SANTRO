# Santro App QA checklist

## Core connection and chat

- [ ] Start the mock Core, connect from the app, and confirm contract/version details.
- [ ] Run `POST /api/v1/mock/voice-cycle`; confirm the orb follows listening, thinking, speaking, and idle.
- [ ] Send normal, slow (then cancel), and failing chat prompts; confirm the live run state and streamed reply.
- [ ] Create, rename, delete, and page through sessions and message history.
- [ ] Confirm Markdown code blocks render as text and Copy copies only the code.

## Memory and settings

- [ ] Create, edit, search, page, and delete facts; confirm `memory.updated` syncs the view.
- [ ] Save and reload every settings section, including watcher arrays, quiet hours, and cloud opt-in.
- [ ] Toggle a tool and verify its tier and untrusted-output marker.

## Approvals, activity, and safety

- [ ] Trigger `approve`; approve and deny a pending action and verify it disappears from the queue.
- [ ] Trigger a dangerous approval and confirm the app-only warning.
- [ ] Confirm approval expiry updates the queue and global prompt.
- [ ] Filter an activity action, inspect its details, and invoke the kill switch from button and `Ctrl+Alt+K`.

## Notifications and desktop controls

- [ ] Enable desktop alerts and trigger low, normal, and high priority notifications.
- [ ] Confirm clicking an in-app or native notification opens Notifications and marks the item read.
- [ ] Hold `Ctrl+Alt+Space` to start PTT and release it to stop.
- [ ] In a packaged Tauri build, verify tray menu, mini window, show/hide, voice-state icon, single-instance, window persistence, and autostart-off default.

## Onboarding and release

- [ ] Complete first-run profile setup, hardware summary, microphone check, and wake phrase check.
- [ ] Run `pnpm typecheck`, `pnpm lint`, `pnpm test`, `pnpm build`, and `pnpm e2e`.
- [ ] Repeat the full flow against the real Core before release.
