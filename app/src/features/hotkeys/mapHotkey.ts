// Global hotkeys. Bindings are Tauri accelerator strings ("CommandOrControl+Alt+Space"), so the
// same value registers a system-wide shortcut in the desktop app and matches key events in the
// window (the browser, dev mode, or when the OS refused the global shortcut).

export type ModeSlotAction = "mode-1" | "mode-2" | "mode-3" | "mode-4";
export type HotkeyAction =
  "ptt" | "kill" | "toggle-window" | "command-palette" | "next-mode" | ModeSlotAction | null;
export type BindableAction = "ptt" | "kill" | "toggleWindow" | "nextMode";
export type HotkeyBindings = Record<BindableAction, string>;

export const DEFAULT_BINDINGS: HotkeyBindings = {
  ptt: "CommandOrControl+Alt+Space",
  kill: "CommandOrControl+Alt+K",
  toggleWindow: "CommandOrControl+Alt+S",
  nextMode: "CommandOrControl+Alt+M",
};

/** Ctrl/Cmd+Alt+1–4: the first four voice modes in display order (not rebindable). */
export const MODE_SLOTS: Record<ModeSlotAction, string> = {
  "mode-1": "CommandOrControl+Alt+1",
  "mode-2": "CommandOrControl+Alt+2",
  "mode-3": "CommandOrControl+Alt+3",
  "mode-4": "CommandOrControl+Alt+4",
};

export function slotIndex(action: ModeSlotAction): number {
  return Number(action.slice(5)) - 1;
}

export const BINDING_LABELS: Record<BindableAction, string> = {
  ptt: "Hold to talk",
  kill: "Kill switch",
  toggleWindow: "Show / hide Santro",
  nextMode: "Next voice mode",
};

type KeyLike = Pick<KeyboardEvent, "ctrlKey" | "metaKey" | "altKey" | "code" | "key"> & {
  shiftKey?: boolean;
};

const MODIFIER_KEYS = new Set(["Control", "Meta", "Alt", "Shift", "AltGraph", "OS"]);
const NAMED: Record<string, string> = {
  Space: "Space",
  Enter: "Enter",
  Tab: "Tab",
  Backspace: "Backspace",
  Delete: "Delete",
  Escape: "Escape",
  Home: "Home",
  End: "End",
  PageUp: "PageUp",
  PageDown: "PageDown",
  ArrowUp: "Up",
  ArrowDown: "Down",
  ArrowLeft: "Left",
  ArrowRight: "Right",
};

/** The accelerator key name for a `KeyboardEvent.code`, or null if it can't be bound. */
function keyName(code: string): string | null {
  if (/^Key[A-Z]$/.test(code)) return code.slice(3);
  if (/^Digit[0-9]$/.test(code)) return code.slice(5);
  if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) return code;
  return NAMED[code] ?? null;
}

type Parsed = { ctrl: boolean; alt: boolean; shift: boolean; key: string };

export function parseAccelerator(accelerator: string): Parsed | null {
  const parts = accelerator.split("+").map((part) => part.trim());
  const key = parts.pop();
  if (!key) return null;
  const parsed: Parsed = { ctrl: false, alt: false, shift: false, key: key.toUpperCase() };
  for (const part of parts) {
    const name = part.toLowerCase();
    if (
      [
        "commandorcontrol",
        "cmdorctrl",
        "control",
        "ctrl",
        "command",
        "cmd",
        "super",
        "meta",
      ].includes(name)
    )
      parsed.ctrl = true;
    else if (["alt", "option"].includes(name)) parsed.alt = true;
    else if (name === "shift") parsed.shift = true;
    else return null;
  }
  return parsed;
}

/** Record a binding from a key press: at least Ctrl/Cmd or Alt, plus one bindable key. */
export function acceleratorFromEvent(event: KeyLike): string | null {
  if (MODIFIER_KEYS.has(event.key)) return null;
  const key = keyName(event.code);
  const ctrl = event.ctrlKey || event.metaKey;
  if (!key || (!ctrl && !event.altKey)) return null;
  return [ctrl && "CommandOrControl", event.altKey && "Alt", event.shiftKey && "Shift", key]
    .filter(Boolean)
    .join("+");
}

/** Does this key event press ``accelerator``? (Extra modifiers don't match.) */
export function matchesAccelerator(accelerator: string, event: KeyLike): boolean {
  const parsed = parseAccelerator(accelerator);
  const key = keyName(event.code);
  if (!parsed || !key) return false;
  return (
    parsed.key === key.toUpperCase() &&
    parsed.ctrl === (event.ctrlKey || event.metaKey) &&
    parsed.alt === event.altKey &&
    parsed.shift === Boolean(event.shiftKey)
  );
}

/** Does releasing this key end a hold of ``accelerator``? Any of its keys counts: people often
 *  let go of the modifiers first, and the shortcut must not stay "held". */
export function releasesAccelerator(accelerator: string, event: KeyLike): boolean {
  const parsed = parseAccelerator(accelerator);
  if (!parsed) return false;
  const key = keyName(event.code);
  if (key && key.toUpperCase() === parsed.key) return true;
  if (parsed.ctrl && (event.key === "Control" || event.key === "Meta")) return true;
  if (parsed.alt && (event.key === "Alt" || event.key === "AltGraph")) return true;
  return parsed.shift && event.key === "Shift";
}

/** "Ctrl+Alt+Space" (Windows/Linux) or "⌘⌥Space" (macOS). */
export function formatAccelerator(accelerator: string, mac: boolean): string {
  const parsed = parseAccelerator(accelerator);
  if (!parsed) return accelerator;
  const key =
    parsed.key.length === 1 ? parsed.key : parsed.key[0] + parsed.key.slice(1).toLowerCase();
  if (mac)
    return `${parsed.ctrl ? "⌘" : ""}${parsed.alt ? "⌥" : ""}${parsed.shift ? "⇧" : ""}${key}`;
  return [parsed.ctrl && "Ctrl", parsed.alt && "Alt", parsed.shift && "Shift", key]
    .filter(Boolean)
    .join("+");
}

/** Problems with a set of bindings, keyed by action ("" for none). */
export function validateBindings(
  bindings: HotkeyBindings,
): Partial<Record<BindableAction, string>> {
  const problems: Partial<Record<BindableAction, string>> = {};
  const seen = new Map<string, BindableAction>();
  for (const action of Object.keys(bindings) as BindableAction[]) {
    const parsed = parseAccelerator(bindings[action]);
    if (!parsed || (!parsed.ctrl && !parsed.alt)) {
      problems[action] = "Use Ctrl/Cmd or Alt with a key.";
      continue;
    }
    const normal = JSON.stringify(parsed);
    const other = seen.get(normal);
    const slot = Object.values(MODE_SLOTS).some(
      (fixed) => JSON.stringify(parseAccelerator(fixed)) === normal,
    );
    if (other) problems[action] = `Already used for “${BINDING_LABELS[other]}”.`;
    else if (slot) problems[action] = "Ctrl+Alt+1–4 pick voice modes.";
    else seen.set(normal, action);
  }
  return problems;
}

export function mapHotkey(
  event: KeyLike,
  bindings: HotkeyBindings = DEFAULT_BINDINGS,
): HotkeyAction {
  if (matchesAccelerator(bindings.ptt, event)) return "ptt";
  if (matchesAccelerator(bindings.kill, event)) return "kill";
  if (matchesAccelerator(bindings.toggleWindow, event)) return "toggle-window";
  if (matchesAccelerator(bindings.nextMode, event)) return "next-mode";
  for (const [action, accelerator] of Object.entries(MODE_SLOTS))
    if (matchesAccelerator(accelerator, event)) return action as ModeSlotAction;
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "k")
    return "command-palette";
  return null;
}
