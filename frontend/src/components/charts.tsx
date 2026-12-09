"use client";

import { useId, useMemo } from "react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
  type TooltipContentProps,
} from "recharts";
import { cn } from "./ui";
import { formatAxis, formatMetric, MAX_SERIES, SERIES_COLORS, usageLevel, type MetricUnit } from "@/lib/metrics";
import type { MetricSeries, TimeRange } from "@/lib/types";

export type ChartStyle = "area" | "line";

/** Stable color per entity: slot = position of the id in the fleet-wide sorted id list. */
export function makeColorFor(allIds: string[]): (id: string) => string {
  const order = [...allIds].sort();
  return (id: string) => {
    const idx = order.indexOf(id);
    return SERIES_COLORS[(idx < 0 ? 0 : idx) % SERIES_COLORS.length];
  };
}

function tickTime(range: TimeRange, t: number): string {
  const d = new Date(t);
  if (range === "7d") return d.toLocaleDateString(undefined, { weekday: "short", day: "numeric" });
  return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

type Row = { t: number } & Record<string, number | null>;

function ChartTooltip({
  active,
  payload,
  label,
  unit,
  names,
}: TooltipContentProps<number, string> & { unit: MetricUnit; names: Record<string, string> }) {
  if (!active || !payload?.length || typeof label !== "number") return null;
  const rows = [...payload]
    .filter((p) => p.dataKey)
    .sort((a, b) => (Number(b.value ?? -Infinity) || 0) - (Number(a.value ?? -Infinity) || 0));
  return (
    <div className="min-w-44 rounded-lg border border-line-strong bg-surface-2/95 px-3 py-2 text-xs shadow-xl backdrop-blur">
      <p className="mb-1.5 text-muted">
        {new Date(label).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
      </p>
      <ul className="space-y-1">
        {rows.map((p) => (
          <li key={String(p.dataKey)} className="flex items-center gap-2">
            <span className="h-0.5 w-3 shrink-0 rounded-full" style={{ background: p.color }} aria-hidden />
            <span className="font-semibold tabular-nums text-fg">
              {formatMetric(unit, typeof p.value === "number" ? p.value : null)}
            </span>
            <span className="truncate text-fg-2">{names[String(p.dataKey)] ?? String(p.dataKey)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function TimeSeriesChart({
  series,
  unit,
  range,
  style = "area",
  colorFor,
  dimmed,
  showLegend = true,
}: {
  series: MetricSeries[];
  unit: MetricUnit;
  range: TimeRange;
  style?: ChartStyle;
  colorFor: (id: string) => string;
  dimmed?: boolean;
  showLegend?: boolean;
}) {
  const shown = series.slice(0, MAX_SERIES);
  const uid = useId().replace(/:/g, "");

  const { rows, names } = useMemo(() => {
    const byT = new Map<number, Row>();
    const names: Record<string, string> = {};
    for (const s of shown) {
      const key = `s_${s.id}`;
      names[key] = s.name;
      for (const [t, v] of s.points) {
        const row = byT.get(t) ?? ({ t } as Row);
        row[key] = v;
        byT.set(t, row);
      }
    }
    return { rows: [...byT.values()].sort((a, b) => a.t - b.t), names };
  }, [shown]);

  const yDomain: [number, number | "auto"] = unit === "pct" ? [0, 100] : [0, "auto"];
  const common = { data: rows, margin: { top: 8, right: 8, bottom: 0, left: 0 } };
  const axes = (
    <>
      <CartesianGrid stroke="var(--grid)" strokeDasharray="0" vertical={false} />
      <XAxis
        dataKey="t"
        type="number"
        scale="time"
        domain={["dataMin", "dataMax"]}
        tickFormatter={(t: number) => tickTime(range, t)}
        tickLine={false}
        axisLine={{ stroke: "var(--axis)" }}
        minTickGap={48}
        tickMargin={6}
      />
      <YAxis
        domain={yDomain}
        tickFormatter={(v: number) => formatAxis(unit, v)}
        tickLine={false}
        axisLine={false}
        width={unit === "pct" ? 38 : 58}
        tickCount={4}
      />
      <Tooltip
        cursor={{ stroke: "var(--muted)", strokeWidth: 1 }}
        content={(props) => <ChartTooltip {...(props as TooltipContentProps<number, string>)} unit={unit} names={names} />}
        isAnimationActive={false}
      />
    </>
  );

  return (
    <div className={cn("flex h-full min-h-0 flex-col transition-opacity", dimmed && "opacity-60")}>
      <div className="min-h-0 flex-1">
        <ResponsiveContainer width="100%" height="100%" minHeight={80}>
          {style === "line" ? (
            <LineChart {...common}>
              {axes}
              {shown.map((s) => (
                <Line
                  key={s.id}
                  dataKey={`s_${s.id}`}
                  type="monotone"
                  stroke={colorFor(s.id)}
                  strokeWidth={2}
                  dot={false}
                  activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--surface)" }}
                  isAnimationActive={false}
                  connectNulls={range === "15m"}
                />
              ))}
            </LineChart>
          ) : (
            <AreaChart {...common}>
              <defs>
                {shown.map((s) => (
                  <linearGradient key={s.id} id={`fill-${uid}-${s.id}`} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor={colorFor(s.id)} stopOpacity={shown.length > 1 ? 0.12 : 0.28} />
                    <stop offset="100%" stopColor={colorFor(s.id)} stopOpacity={0} />
                  </linearGradient>
                ))}
              </defs>
              {axes}
              {shown.map((s) => (
                <Area
                  key={s.id}
                  dataKey={`s_${s.id}`}
                  type="monotone"
                  stroke={colorFor(s.id)}
                  strokeWidth={2}
                  fill={`url(#fill-${uid}-${s.id})`}
                  dot={false}
                  activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--surface)" }}
                  isAnimationActive={false}
                  connectNulls={range === "15m"}
                />
              ))}
            </AreaChart>
          )}
        </ResponsiveContainer>
      </div>
      {showLegend && shown.length > 1 && (
        <ul className="mt-1 flex flex-wrap gap-x-3 gap-y-1 px-1 text-xs text-fg-2">
          {shown.map((s) => (
            <li key={s.id} className="flex min-w-0 items-center gap-1.5">
              <span
                className={cn("shrink-0 rounded-sm", style === "line" ? "h-0.5 w-3" : "h-2.5 w-2.5")}
                style={{ background: colorFor(s.id) }}
                aria-hidden
              />
              <span className="truncate">{s.name}</span>
            </li>
          ))}
          {series.length > MAX_SERIES && (
            <li className="text-muted">+{series.length - MAX_SERIES} more (narrow the selection)</li>
          )}
        </ul>
      )}
    </div>
  );
}

/** Tiny trend line for stat tiles; no axes, no hover. */
export function Sparkline({ points, color = "var(--series-1)" }: { points: [number, number | null][]; color?: string }) {
  const gradId = `spark-${useId().replace(/:/g, "")}`;
  const data = points.map(([t, v]) => ({ t, v }));
  if (data.filter((d) => d.v !== null).length < 2) return null;
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={data} margin={{ top: 2, right: 0, bottom: 0, left: 0 }}>
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity={0.25} />
            <stop offset="100%" stopColor={color} stopOpacity={0} />
          </linearGradient>
        </defs>
        <YAxis hide domain={[0, "auto"]} />
        <Area dataKey="v" type="monotone" stroke={color} strokeWidth={1.5} fill={`url(#${gradId})`} dot={false} isAnimationActive={false} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

const levelBar: Record<string, string> = {
  ok: "bg-[var(--series-1)]",
  warning: "bg-warning",
  critical: "bg-critical",
  unknown: "bg-surface-3",
};

/** Horizontal usage meter; the number is always printed next to it. */
export function UsageBar({ label, pct, detail }: { label: string; pct: number | null | undefined; detail?: string }) {
  const v = typeof pct === "number" && Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : null;
  const level = usageLevel(v);
  return (
    <div className="grid grid-cols-[3.5rem_1fr_auto] items-center gap-2 text-xs">
      <span className="text-muted">{label}</span>
      <div className="h-1.5 overflow-hidden rounded-full bg-surface-3" role="meter" aria-valuenow={v ?? undefined} aria-valuemin={0} aria-valuemax={100} aria-label={label}>
        <div className={cn("h-full rounded-full transition-[width] duration-500", levelBar[level])} style={{ width: `${v ?? 0}%` }} />
      </div>
      <span className="min-w-[3.5rem] text-right tabular-nums text-fg-2">
        {v === null ? "—" : `${Math.round(v)}%`}
        {detail && <span className="ml-1 hidden text-muted sm:inline">{detail}</span>}
      </span>
    </div>
  );
}

/** Ring gauge for a single percentage. */
export function RingGauge({ pct, size = 96 }: { pct: number | null | undefined; size?: number }) {
  const v = typeof pct === "number" && Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : null;
  const level = usageLevel(v);
  const stroke = level === "critical" ? "var(--critical)" : level === "warning" ? "var(--warning)" : "var(--series-1)";
  const r = 42;
  const c = 2 * Math.PI * r;
  const arc = 0.75; // 270° gauge
  return (
    <svg viewBox="0 0 100 100" width={size} height={size} role="img" aria-label={v === null ? "no data" : `${Math.round(v)}%`}>
      <g transform="rotate(135 50 50)">
        <circle cx="50" cy="50" r={r} fill="none" stroke="var(--surface-3)" strokeWidth="8" strokeLinecap="round" strokeDasharray={`${c * arc} ${c}`} />
        {v !== null && (
          <circle
            cx="50"
            cy="50"
            r={r}
            fill="none"
            stroke={stroke}
            strokeWidth="8"
            strokeLinecap="round"
            strokeDasharray={`${(c * arc * v) / 100} ${c}`}
            style={{ transition: "stroke-dasharray 500ms ease" }}
          />
        )}
      </g>
      <text x="50" y="56" textAnchor="middle" fontSize="20" fontWeight="600" fill="var(--fg)" className="tabular-nums">
        {v === null ? "—" : `${Math.round(v)}%`}
      </text>
    </svg>
  );
}
