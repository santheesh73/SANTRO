import { useEffect, useRef } from "react";
import { MicOff } from "lucide-react";
import { useMode } from "../../stores/mode";
import { useVoice } from "../../stores/voice";

/** "r, g, b" of a CSS colour custom property (the mode's orb palette), with a fallback. */
function rgbOf(style: CSSStyleDeclaration, name: string, fallback: string): string {
  const value = style.getPropertyValue(name).trim();
  const hex = /^#([0-9a-f]{6})$/i.exec(value)?.[1];
  if (hex) return [0, 2, 4].map((at) => parseInt(hex.slice(at, at + 2), 16)).join(", ");
  const rgb = /^rgba?\(([^)]+)\)$/.exec(value)?.[1];
  return rgb ? rgb.split(",").slice(0, 3).join(",") : fallback;
}

const stars = Array.from({ length: 112 }, (_, index) => ({
  angle: index * 2.399963,
  ring: 50 + ((index * 31) % 67),
  size: 0.35 + ((index * 7) % 12) / 11,
  light: 0.12 + ((index * 13) % 29) / 46,
}));

export function Orb() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const state = useVoice((voice) => voice.status.state);
  const mode = useMode((value) => value.active?.id);

  useEffect(() => {
    const element = canvas.current;
    const context = element?.getContext("2d");
    if (!element || !context || state === "disabled" || state === "muted") return;

    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    const scale = Math.min(devicePixelRatio || 1, 2);
    element.width = 256 * scale;
    element.height = 256 * scale;
    context.scale(scale, scale);
    let animation = 0;
    let level = 0;
    let last = -Infinity;
    // Idle needs no 60 fps: 20 is smooth enough for the slow drift and keeps CPU low (C11).
    const frameMs = state === "idle" ? 1000 / 20 : 0;

    function animate(time: number) {
      if (!context) return;
      if (time - last < frameMs) {
        animation = requestAnimationFrame(animate);
        return;
      }
      last = time;
      context.clearRect(0, 0, 256, 256);
      const reduced = motion.matches;
      const t = reduced ? 0 : time / 1000;
      level += (useVoice.getState().level - level) * 0.14;
      // Read every frame: the colours ease over 600 ms when the mode changes.
      const style = getComputedStyle(document.documentElement);
      const bright = rgbOf(style, "--orb-1", "125, 237, 255");
      const deep = rgbOf(style, "--orb-2", "34, 211, 238");
      const amplitude = state === "listening" || state === "speaking" ? level * 12 : 0;
      const spin = state === "thinking" ? 0.52 : 0.08;

      for (const [index, star] of stars.entries()) {
        const angle = star.angle + t * spin * (index % 2 ? 1 : -0.7);
        const radius = star.ring + amplitude + (reduced ? 0 : Math.sin(t * 0.7 + index) * 2);
        const x = 128 + Math.cos(angle) * radius;
        const y = 128 + Math.sin(angle) * radius * (index % 4 === 0 ? 0.82 : 1);
        context.fillStyle = `rgba(${index % 5 === 0 ? deep : bright}, ${star.light})`;
        context.beginPath();
        context.arc(x, y, star.size, 0, Math.PI * 2);
        context.fill();
      }
      if (!reduced && !document.hidden) animation = requestAnimationFrame(animate);
    }

    function refresh() {
      cancelAnimationFrame(animation);
      animation = requestAnimationFrame(animate);
    }

    refresh();
    // With reduced motion the stars are drawn once: redraw after the colour transition.
    const settled = setTimeout(refresh, 650);
    motion.addEventListener("change", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearTimeout(settled);
      cancelAnimationFrame(animation);
      motion.removeEventListener("change", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [state, mode]);

  return (
    <div
      className="orb"
      data-state={state}
      data-mode={mode ?? "normal"}
      data-testid="voice-orb"
      aria-label={`Voice ${state}`}
      role="img"
    >
      <div className="orb-grid" aria-hidden="true" />
      <div className="orb-ring outer" aria-hidden="true" />
      <div className="orb-ring middle" aria-hidden="true" />
      <div className="orb-ring inner" aria-hidden="true" />
      <div className="orb-core" aria-hidden="true" />
      <canvas ref={canvas} aria-hidden="true" />
      {state === "muted" && <MicOff className="orb-mute" aria-hidden="true" />}
    </div>
  );
}
