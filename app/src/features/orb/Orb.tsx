import { useEffect, useRef } from "react";
import { MicOff } from "lucide-react";
import { useVoice } from "../../stores/voice";

const stars = Array.from({ length: 112 }, (_, index) => ({
  angle: index * 2.399963,
  ring: 50 + ((index * 31) % 67),
  size: 0.35 + ((index * 7) % 12) / 11,
  light: 0.12 + ((index * 13) % 29) / 46,
}));

export function Orb() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const state = useVoice((voice) => voice.status.state);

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
      const amplitude = state === "listening" || state === "speaking" ? level * 12 : 0;
      const spin = state === "thinking" ? 0.52 : 0.08;

      for (const [index, star] of stars.entries()) {
        const angle = star.angle + t * spin * (index % 2 ? 1 : -0.7);
        const radius = star.ring + amplitude + (reduced ? 0 : Math.sin(t * 0.7 + index) * 2);
        const x = 128 + Math.cos(angle) * radius;
        const y = 128 + Math.sin(angle) * radius * (index % 4 === 0 ? 0.82 : 1);
        context.fillStyle = `rgba(125, 237, 255, ${star.light})`;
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
    motion.addEventListener("change", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      cancelAnimationFrame(animation);
      motion.removeEventListener("change", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [state]);

  return (
    <div
      className="orb"
      data-state={state}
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
