// Wires the desktop shell to the UI: global shortcuts, tray menu actions and the tray icon's
// voice state. Renders nothing. Outside the desktop app it only loads the preferences.
import { useEffect } from "react";
import { useVoice } from "../stores/voice";
import { useMode } from "../stores/mode";
import { MODE_SLOTS, slotIndex } from "../features/hotkeys/mapHotkey";
import type { ModeSlotAction } from "../features/hotkeys/mapHotkey";
import { cycleMode, switchMode } from "../features/modes/api";
import {
  desktop,
  onTrayAction,
  registerShortcuts,
  setTrayMode,
  setTrayState,
  toggleMainWindow,
  trayStateFor,
} from "./bridge";
import { pttStart, pttStop, pttToggle, runMorningBrief, toggleMute } from "./actions";
import { usePrefs } from "./prefs";

export function DesktopShell({ onKill }: { onKill: () => void }) {
  const loaded = usePrefs((state) => state.loaded);
  const bindings = usePrefs((state) => state.bindings);

  useEffect(() => {
    void usePrefs.getState().load();
  }, []);

  useEffect(() => {
    if (!loaded || !desktop()) return;
    let cancelled = false;
    void registerShortcuts({
      [bindings.ptt]: (state) => void (state === "Pressed" ? pttStart() : pttStop()),
      [bindings.kill]: (state) => state === "Pressed" && onKill(),
      [bindings.toggleWindow]: (state) => state === "Pressed" && void toggleMainWindow(),
      [bindings.nextMode]: (state) => state === "Pressed" && void cycleMode(),
      ...Object.fromEntries(
        Object.entries(MODE_SLOTS).map(([action, accelerator]) => [
          accelerator,
          (state: "Pressed" | "Released") => {
            const mode = useMode.getState().modes[slotIndex(action as ModeSlotAction)];
            if (state === "Pressed" && mode) void switchMode(mode.id);
          },
        ]),
      ),
    }).then((refused) => {
      if (!cancelled) usePrefs.getState().setRefused(refused);
    });
    return () => {
      cancelled = true;
    };
  }, [loaded, bindings, onKill]);

  useEffect(() => {
    let stop: (() => void) | undefined;
    let cancelled = false;
    void onTrayAction((action) => {
      if (action === "ptt") void pttToggle();
      else if (action === "mute") void toggleMute();
      else if (action === "brief") void runMorningBrief();
      else if (action === "kill") onKill();
      else if (action === "next-mode") void cycleMode();
      else if (action.startsWith("mode:")) void switchMode(action.slice(5));
    }).then((unlisten) => {
      if (cancelled) unlisten();
      else stop = unlisten;
    });
    return () => {
      cancelled = true;
      stop?.();
    };
  }, [onKill]);

  useEffect(() => {
    if (!desktop()) return;
    const sync = () => {
      const { status } = useVoice.getState();
      void setTrayState(trayStateFor(status.state, status.running));
    };
    sync();
    return useVoice.subscribe((next, previous) => {
      if (next.status !== previous.status) sync();
    });
  }, []);

  useEffect(() => {
    if (!desktop()) return;
    const active = useMode.getState().active;
    if (active) void setTrayMode(active.id);
    return useMode.subscribe((next, previous) => {
      if (next.active && next.active.id !== previous.active?.id) void setTrayMode(next.active.id);
    });
  }, []);

  return null;
}

/** Whether an action's key is handled by a registered global shortcut (so the window skips it). */
export function handledGlobally(accelerator: string): boolean {
  return (
    desktop() && usePrefs.getState().loaded && !usePrefs.getState().refused.includes(accelerator)
  );
}
