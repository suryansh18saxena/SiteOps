const BYTE_UNITS = ["B", "KB", "MB", "GB", "TB", "PB"];

export function isNum(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

export function formatBytes(v: number | null | undefined, digits = 1): string {
  if (!isNum(v)) return "—";
  let n = Math.abs(v);
  let u = 0;
  while (n >= 1024 && u < BYTE_UNITS.length - 1) {
    n /= 1024;
    u += 1;
  }
  const sign = v < 0 ? "-" : "";
  return `${sign}${n.toFixed(u === 0 ? 0 : n < 10 ? digits : 0)} ${BYTE_UNITS[u]}`;
}

export function formatRate(v: number | null | undefined): string {
  return isNum(v) ? `${formatBytes(v)}/s` : "—";
}

export function formatPct(v: number | null | undefined, digits = 0): string {
  return isNum(v) ? `${v.toFixed(digits)}%` : "—";
}

export function formatNumber(v: number | null | undefined, digits = 2): string {
  return isNum(v) ? v.toFixed(digits) : "—";
}

export function formatDuration(seconds: number | null | undefined): string {
  if (!isNum(seconds)) return "—";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

export function timeAgo(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "—";
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.round(h / 24)}d ago`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? "—"
    : d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
