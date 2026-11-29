export type HotkeyAction = "ptt" | "kill" | "toggle-window" | "command-palette" | null;

export function mapHotkey(
  event: Pick<KeyboardEvent, "ctrlKey" | "metaKey" | "altKey" | "code" | "key">,
): HotkeyAction {
  const key = event.key.toLowerCase();
  if ((event.ctrlKey || event.metaKey) && event.altKey && event.code === "Space") return "ptt";
  if ((event.ctrlKey || event.metaKey) && event.altKey && key === "k") return "kill";
  if ((event.ctrlKey || event.metaKey) && event.altKey && key === "s") return "toggle-window";
  if ((event.ctrlKey || event.metaKey) && key === "k") return "command-palette";
  return null;
}
