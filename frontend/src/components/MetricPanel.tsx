"use client";

import { TimeSeriesChart, type ChartStyle } from "./charts";
import { Card, CardHeader, Skeleton } from "./ui";
import { useMetrics } from "@/lib/hooks";
import { formatMetric, getMetric, SERIES_COLORS } from "@/lib/metrics";
import type { MetricScope, TimeRange } from "@/lib/types";

/** One metric for one server/site as a chart card (detail pages). */
export function MetricPanel({
  scope,
  id,
  metric,
  range,
  style = "area",
  colorSlot = 0,
  title,
}: {
  scope: MetricScope;
  id: string;
  metric: string;
  range: TimeRange;
  style?: ChartStyle;
  colorSlot?: number;
  title?: string;
}) {
  const def = getMetric(scope, metric);
  const { data, error, isValidating } = useMetrics(scope, def.key, range, [id]);
  const series = data?.series ?? [];
  const values = series[0]?.points.map(([, v]) => v).filter((v): v is number => v !== null) ?? [];
  const latest = values.at(-1);
  const peak = values.length ? Math.max(...values) : null;
  const color = SERIES_COLORS[colorSlot % SERIES_COLORS.length];

  return (
    <Card className="flex h-64 flex-col">
      <CardHeader
        title={title ?? def.label}
        subtitle={values.length ? `now ${formatMetric(def.unit, latest)} · peak ${formatMetric(def.unit, peak)}` : undefined}
      />
      <div className="min-h-0 flex-1 px-2 pb-2 pt-2">
        {error ? (
          <p className="px-2 text-sm text-muted">Couldn&apos;t load this metric.</p>
        ) : !data ? (
          <Skeleton className="mx-2 h-full" />
        ) : !values.length ? (
          <p className="flex h-full items-center justify-center text-sm text-muted">No data in this range yet.</p>
        ) : (
          <TimeSeriesChart
            series={series}
            unit={def.unit}
            range={range}
            style={style}
            colorFor={() => color}
            dimmed={isValidating && !data}
            showLegend={false}
          />
        )}
      </div>
    </Card>
  );
}

export function StatTile({ label, value, sub }: { label: string; value: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <Card className="px-4 py-3">
      <p className="text-xs text-muted">{label}</p>
      <p className="mt-1 truncate text-xl font-semibold tabular-nums tracking-tight text-fg">{value}</p>
      {sub && <p className="mt-0.5 truncate text-xs text-muted">{sub}</p>}
    </Card>
  );
}

export { getMetric };
