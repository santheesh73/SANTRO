// Voice-mode REST calls (contract 1.7.0), with the connection's token.
import { createCoreClient } from "../../api/client";
import type { components } from "../../api/schema";
import { coreToken } from "../../stores/connection";
import { nextMode, useMode } from "../../stores/mode";

export type ModePatch = components["schemas"]["ModePatch"];
type Source = components["schemas"]["ModeSwitch"]["source"];

const core = () => createCoreClient(coreToken);

export async function loadModes(): Promise<void> {
  const { data } = await core().GET("/api/v1/modes");
  if (data) useMode.getState().setModes(data);
}

/** Switch; returns an error message, or null. The store updates from `mode.changed`. */
export async function switchMode(mode: string, source: Source = "app"): Promise<string | null> {
  const { error } = await core().PUT("/api/v1/modes/active", { body: { mode, source } });
  return error ? error.error.message : null;
}

export async function previewMode(mode: string, text?: string): Promise<string | null> {
  const { error } = await core().POST("/api/v1/modes/{mode_id}/preview", {
    params: { path: { mode_id: mode } },
    body: text ? { text } : {},
  });
  return error ? error.error.message : null;
}

export async function editMode(mode: string, patch: ModePatch): Promise<string | null> {
  const { data, error } = await core().PATCH("/api/v1/modes/{mode_id}", {
    params: { path: { mode_id: mode } },
    body: patch,
  });
  if (data) await loadModes(); // the active mode also arrives as `mode.changed`
  return error ? error.error.message : null;
}

export async function resetMode(mode: string): Promise<string | null> {
  const { error } = await core().POST("/api/v1/modes/{mode_id}/reset", {
    params: { path: { mode_id: mode } },
  });
  if (!error) await loadModes();
  return error ? error.error.message : null;
}

/** Ctrl+Alt+M and the tray's "Next mode": the next mode that can speak here. */
export async function cycleMode(): Promise<string | null> {
  const { modes, active } = useMode.getState();
  const next = nextMode(modes, active?.id);
  return next ? switchMode(next.id) : null;
}
