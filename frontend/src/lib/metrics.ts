import { formatBytes, formatNumber, formatPct, formatRate } from "./format";
import type { MetricScope, TimeRange } from "./types";

export type MetricUnit = "pct" | "bytes" | "rate" | "number";

export interface MetricDef {
  key: string;
  label: string;
  short: string;
  unit: MetricUnit;
}

export const SERVER_METRICS: MetricDef[] = [
  { key: "cpu_pct", label: "CPU usage", short: "CPU", unit: "pct" },
  { key: "mem_pct", label: "Memory usage", short: "Memory", unit: "pct" },
  { key: "disk_pct", label: "Disk usage", short: "Disk", unit: "pct" },
  { key: "load1", label: "Load average (1m)", short: "Load", unit: "number" },
  { key: "net_rx_bps", label: "Network in", short: "Net in", unit: "rate" },
  { key: "net_tx_bps", label: "Network out", short: "Net out", unit: "rate" },
  { key: "disk_read_bps", label: "Disk read", short: "Disk read", unit: "rate" },
  { key: "disk_write_bps", label: "Disk write", short: "Disk write", unit: "rate" },
];

export const SITE_METRICS: MetricDef[] = [
  { key: "cpu_pct", label: "Container CPU", short: "CPU", unit: "pct" },
  { key: "mem_pct", label: "Container memory (% of limit)", short: "Memory", unit: "pct" },
  { key: "mem_bytes", label: "Container memory used", short: "Memory", unit: "bytes" },
  { key: "net_rx_bps", label: "Container network in", short: "Net in", unit: "rate" },
  { key: "net_tx_bps", label: "Container network out", short: "Net out", unit: "rate" },
];

export function metricsFor(scope: MetricScope): MetricDef[] {
  return scope === "server" ? SERVER_METRICS : SITE_METRICS;
}

export function getMetric(scope: MetricScope, key: string): MetricDef {
  return metricsFor(scope).find((m) => m.key === key) ?? metricsFor(scope)[0];
}

export function formatMetric(unit: MetricUnit, v: number | null | undefined): string {
  switch (unit) {
    case "pct":
      return formatPct(v, 1);
    case "bytes":
      return formatBytes(v);
    case "rate":
      return formatRate(v);
    default:
      return formatNumber(v);
  }
}

export function formatAxis(unit: MetricUnit, v: number): string {
  switch (unit) {
    case "pct":
      return `${Math.round(v)}%`;
    case "bytes":
      return formatBytes(v, 0);
    case "rate":
      return formatBytes(v, 0);
    default:
      return Number.isInteger(v) ? String(v) : v.toFixed(1);
  }
}

export const TIME_RANGES: { value: TimeRange; label: string; refreshMs: number }[] = [
  { value: "15m", label: "15m", refreshMs: 15_000 },
  { value: "1h", label: "1h", refreshMs: 15_000 },
  { value: "6h", label: "6h", refreshMs: 60_000 },
  { value: "24h", label: "24h", refreshMs: 120_000 },
  { value: "7d", label: "7d", refreshMs: 300_000 },
];

/** Fixed categorical order (validated dark steps); a series keeps its slot for its whole life. */
export const SERIES_COLORS = [
  "var(--series-1)",
  "var(--series-2)",
  "var(--series-3)",
  "var(--series-4)",
  "var(--series-5)",
  "var(--series-6)",
  "var(--series-7)",
  "var(--series-8)",
];

export const MAX_SERIES = SERIES_COLORS.length;

/** Usage-level state for a percentage, for bars and badges (always shown with its number). */
export function usageLevel(pct: number | null | undefined): "ok" | "warning" | "critical" | "unknown" {
  if (typeof pct !== "number" || !Number.isFinite(pct)) return "unknown";
  if (pct >= 90) return "critical";
  if (pct >= 75) return "warning";
  return "ok";
}
