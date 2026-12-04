// Wires the desktop shell to the UI: global shortcuts, tray menu actions and the tray icon's
// voice state. Renders nothing. Outside the desktop app it only loads the preferences.
import { useEffect } from "react";
import { useVoice } from "../stores/voice";
import {
  desktop,
  onTrayAction,
  registerShortcuts,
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

  return null;
}

/** Whether an action's key is handled by a registered global shortcut (so the window skips it). */
export function handledGlobally(accelerator: string): boolean {
  return (
    desktop() && usePrefs.getState().loaded && !usePrefs.getState().refused.includes(accelerator)
  );
}
