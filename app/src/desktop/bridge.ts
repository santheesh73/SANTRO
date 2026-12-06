// The Tauri shell, behind one module. Every call is a no-op (or a browser fallback) outside the
// desktop app, so the same UI runs in a browser against the mock and in tests.
import { invoke, isTauri } from "@tauri-apps/api/core";
import type { components } from "../api/schema";

type VoiceState = components["schemas"]["VoiceStatus"]["state"];
export type TrayAction = "ptt" | "mute" | "brief" | "kill" | "next-mode" | `mode:${string}`;
export type ShortcutHandler = (state: "Pressed" | "Released") => void;

export const desktop = (): boolean => isTauri();

/** The tray icon follows voice state; "off" when voice isn't running. */
export function trayStateFor(state: VoiceState, running: boolean): string {
  if (!running || state === "disabled") return "off";
  return state;
}

export async function setTrayState(state: string): Promise<void> {
  if (desktop()) await invoke("set_tray_state", { state }).catch(() => undefined);
}

/** Tick the active mode in the tray's Mode submenu. */
export async function setTrayMode(mode: string): Promise<void> {
  if (desktop()) await invoke("set_tray_mode", { mode }).catch(() => undefined);
}

export async function toggleMainWindow(): Promise<void> {
  if (desktop()) await invoke("toggle_main");
}

export async function showMainWindow(): Promise<void> {
  if (desktop()) await invoke("show_main_window");
  else window.focus();
}

export async function toggleMiniWindow(): Promise<void> {
  if (desktop()) await invoke("toggle_mini");
}

export async function onTrayAction(handler: (action: TrayAction) => void): Promise<() => void> {
  if (!desktop()) return () => undefined;
  const { listen } = await import("@tauri-apps/api/event");
  return listen<TrayAction>("tray-action", (event) => handler(event.payload));
}

/** Register system-wide shortcuts. Returns the ones the OS refused (taken by another app). */
export async function registerShortcuts(
  shortcuts: Record<string, ShortcutHandler>,
): Promise<string[]> {
  if (!desktop()) return [];
  const { register, unregisterAll } = await import("@tauri-apps/plugin-global-shortcut");
  await unregisterAll();
  const refused: string[] = [];
  for (const [accelerator, handler] of Object.entries(shortcuts)) {
    try {
      await register(accelerator, (event) => handler(event.state));
    } catch {
      refused.push(accelerator);
    }
  }
  return refused;
}

// ----------------------------------------------------------------------------- notifications

export async function nativeAlertsAllowed(): Promise<boolean> {
  if (desktop()) {
    const { isPermissionGranted } = await import("@tauri-apps/plugin-notification");
    return isPermissionGranted();
  }
  return "Notification" in window && Notification.permission === "granted";
}

export async function requestNativeAlerts(): Promise<boolean> {
  if (desktop()) {
    const { isPermissionGranted, requestPermission } =
      await import("@tauri-apps/plugin-notification");
    return (await isPermissionGranted()) || (await requestPermission()) === "granted";
  }
  if (!("Notification" in window)) return false;
  return (await Notification.requestPermission()) === "granted";
}

/** Show a native notification. ``onClick`` runs where the platform reports clicks (browser);
 *  the desktop app instead routes to the item when the window is focused soon after. */
export async function showNative(
  options: { title: string; body: string; tag: string; silent: boolean },
  onClick: () => void,
): Promise<void> {
  if (desktop()) {
    const { sendNotification } = await import("@tauri-apps/plugin-notification");
    sendNotification({ title: options.title, body: options.body, silent: options.silent });
    return;
  }
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  const notice = new Notification(options.title, {
    body: options.body,
    tag: options.tag,
    silent: options.silent,
  });
  notice.onclick = () => {
    onClick();
    notice.close();
  };
}

// ----------------------------------------------------------------------------- autostart

export async function autostartEnabled(): Promise<boolean | null> {
  if (!desktop()) return null;
  const { isEnabled } = await import("@tauri-apps/plugin-autostart");
  return isEnabled();
}

export async function setAutostart(on: boolean): Promise<void> {
  if (!desktop()) return;
  const { enable, disable } = await import("@tauri-apps/plugin-autostart");
  await (on ? enable() : disable());
}

// ----------------------------------------------------------------------------- preferences

const STORE_FILE = "desktop.json";

/** Read a desktop preference: the Tauri store in the app, localStorage in a browser. */
export async function readPreference<T>(key: string): Promise<T | undefined> {
  if (desktop()) {
    const { load } = await import("@tauri-apps/plugin-store");
    const store = await load(STORE_FILE, { defaults: {}, autoSave: true });
    return (await store.get<T>(key)) ?? undefined;
  }
  try {
    const raw = localStorage.getItem(`santro.${key}`);
    return raw == null ? undefined : (JSON.parse(raw) as T);
  } catch {
    return undefined;
  }
}

export async function writePreference(key: string, value: unknown): Promise<void> {
  if (desktop()) {
    const { load } = await import("@tauri-apps/plugin-store");
    const store = await load(STORE_FILE, { defaults: {}, autoSave: true });
    await store.set(key, value);
    await store.save();
    return;
  }
  try {
    localStorage.setItem(`santro.${key}`, JSON.stringify(value));
  } catch {
    // Private mode: the preference lasts until the window closes.
  }
}
