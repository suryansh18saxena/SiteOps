// The landing page's one moving element: an agent's heartbeat, drawn as a pulse trace.
// One beat = one report from a server; the animation is off under prefers-reduced-motion.

const BEAT = "l14 0 6 -14 7 30 7 -70 8 80 6 -26 5 0";

function trace(startX: number, beats: number, gap: number): string {
  let d = `M${startX} 64`;
  for (let i = 0; i < beats; i += 1) d += ` h${gap} ${BEAT}`;
  return `${d} h${gap}`;
}

export default function Heartbeat() {
  const d = trace(0, 4, 86);
  return (
    <svg
      viewBox="0 0 640 104"
      className="h-auto w-full"
      role="img"
      aria-label="A server's heartbeat: one report every 15 seconds"
    >
      <defs>
        <linearGradient id="pulse-fade" x1="0" x2="1" y1="0" y2="0">
          <stop offset="0" stopColor="var(--good)" stopOpacity="0" />
          <stop offset="0.25" stopColor="var(--good)" stopOpacity="0.9" />
          <stop offset="1" stopColor="var(--good)" stopOpacity="1" />
        </linearGradient>
      </defs>
      <line x1="0" x2="640" y1="64" y2="64" stroke="var(--grid)" strokeWidth="1" />
      <path d={d} fill="none" stroke="var(--axis)" strokeWidth="1.5" strokeLinejoin="round" />
      <path
        d={d}
        className="pulse-trace"
        fill="none"
        stroke="url(#pulse-fade)"
        strokeWidth="2.5"
        strokeLinejoin="round"
        strokeLinecap="round"
        pathLength={1000}
      />
    </svg>
  );
}
