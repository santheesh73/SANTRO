import { Briefcase, Circle, Flame, Sparkles, Sun } from "lucide-react";
import type { LucideProps } from "lucide-react";

const ICONS = { circle: Circle, flame: Flame, sun: Sun, briefcase: Briefcase };

/** A preset's icon by name; custom modes get a generic one. */
export function ModeIcon({ name, ...props }: { name: string } & LucideProps) {
  const Icon = ICONS[name as keyof typeof ICONS] ?? Sparkles;
  return <Icon aria-hidden="true" {...props} />;
}
