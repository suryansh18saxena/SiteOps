"use client";

import Link from "next/link";
import useSWR from "swr";
import type { ComponentType, ReactNode } from "react";
import {
  Activity,
  BarChart3,
  Boxes,
  Gauge,
  LayoutGrid,
  LineChart as LineChartIcon,
  ScrollText,
  Server,
  TrendingUp,
} from "lucide-react";
import { RingGauge, Sparkline, TimeSeriesChart, UsageBar, makeColorFor, type ChartStyle } from "../charts";
import { cn, Field, Input, Segmented, Select, Skeleton, StatusDot, StatusPill } from "../ui";
import { fetchJson, useMetrics } from "@/lib/hooks";
import { formatDuration, isNum, timeAgo } from "@/lib/format";
import { formatMetric, getMetric, metricsFor, SITE_METRICS, usageLevel } from "@/lib/metrics";
import type {
  AuditEntry,
  FleetResponse,
  FleetServer,
  FleetSite,
  Me,
  MetricScope,
  Paginated,
  TimeRange,
} from "@/lib/types";

/* ======================================================================= */
/* context + registry types                                                 */
/* ======================================================================= */

export interface WidgetCtx {
  fleet: FleetResponse | undefined;
  me: Me;
  range: TimeRange;
}

type AnyConfig = Record<string, unknown>;

export interface WidgetDef<C extends AnyConfig = AnyConfig> {
  type: string;
  name: string;
  description: string;
  icon: ComponentType<{ className?: string }>;
  size: { w: number; h: number; minW: number; minH: number; mobileH: number };
  defaultConfig: C;
  title: (config: C, ctx: WidgetCtx) => string;
  subtitle?: (config: C, ctx: WidgetCtx) => string | undefined;
  Component: ComponentType<{ config: C; ctx: WidgetCtx }>;
  Editor?: ComponentType<{ config: C; onChange: (c: C) => void; ctx: WidgetCtx }>;
  adminOnly?: boolean;
}

function allSites(fleet: FleetResponse | undefined): (FleetSite & { server: FleetServer })[] {
  return (fleet?.servers ?? []).flatMap((server) => server.sites.map((s) => ({ ...s, server })));
}

function siteName(s: FleetSite) {
  return s.display_name || s.container_name;
}

function Loading() {
  return (
    <div className="space-y-2 p-1">
      <Skeleton className="h-4 w-1/3" />
      <Skeleton className="h-24 w-full" />
    </div>
  );
}

function WidgetEmpty({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-2 text-center text-sm text-muted">
      {children}
      {action}
    </div>
  );
}

/* ======================================================================= */
/* 1. Fleet overview KPIs                                                   */
/* ======================================================================= */

function Kpi({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "warning" | "critical" }) {
  return (
    <div className="flex min-w-0 flex-col justify-between rounded-lg border border-line bg-surface-2 px-3 py-2.5">
      <p className="truncate text-xs text-muted">{label}</p>
      <p className="mt-1 text-2xl font-semibold tabular-nums tracking-tight text-fg">{value}</p>
      {sub && (
        <p className={cn("mt-0.5 truncate text-xs", tone === "critical" ? "text-critical" : tone === "warning" ? "text-warning" : "text-muted")}>
          {sub}
        </p>
      )}
    </div>
  );
}

function avg(values: (number | null | undefined)[]): number | null {
  const v = values.filter(isNum);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
}

function FleetKpis({ ctx }: { ctx: WidgetCtx }) {
  if (!ctx.fleet) return <Loading />;
  const servers = ctx.fleet.servers;
  const online = servers.filter((s) => s.status === "online");
  const sites = allSites(ctx.fleet);
  const running = sites.filter((s) => s.status === "active");
  const unhealthy = sites.filter((s) => s.health === "unhealthy").length;
  const offline = servers.filter((s) => s.status === "offline").length;
  const cpu = avg(online.map((s) => s.last_metrics?.cpu_pct));
  const mem = avg(online.map((s) => s.last_metrics?.mem_pct));
  const disk = Math.max(0, ...online.map((s) => s.last_metrics?.disk_pct ?? 0));
  const issues = offline + unhealthy + (sites.length - running.length);

  return (
    <div className="grid h-full auto-rows-fr grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
      <Kpi label="Servers online" value={`${online.length}/${servers.length}`} sub={offline ? `${offline} offline` : "All reachable"} tone={offline ? "critical" : undefined} />
      <Kpi label="Sites running" value={`${running.length}/${sites.length}`} sub={unhealthy ? `${unhealthy} unhealthy` : "No failing healthchecks"} tone={unhealthy ? "warning" : undefined} />
      <Kpi label="Avg CPU" value={formatMetric("pct", cpu)} sub="online servers" tone={usageLevel(cpu) === "critical" ? "critical" : usageLevel(cpu) === "warning" ? "warning" : undefined} />
      <Kpi label="Avg memory" value={formatMetric("pct", mem)} sub="online servers" tone={usageLevel(mem) === "critical" ? "critical" : usageLevel(mem) === "warning" ? "warning" : undefined} />
      <Kpi label="Fullest disk" value={online.length ? formatMetric("pct", disk) : "—"} sub="highest across fleet" tone={usageLevel(disk) === "critical" ? "critical" : usageLevel(disk) === "warning" ? "warning" : undefined} />
      <Kpi label="Needs attention" value={issues} sub={issues ? "offline, stopped or unhealthy" : "Everything healthy"} tone={issues ? "warning" : undefined} />
    </div>
  );
}

/* ======================================================================= */
/* 2. Metric chart                                                          */
/* ======================================================================= */

export interface ChartConfig extends AnyConfig {
  title?: string;
  scope: MetricScope;
  metric: string;
  targets: string[];
  style: ChartStyle;
}

function entityIds(scope: MetricScope, fleet: FleetResponse | undefined): string[] {
  return scope === "server"
    ? (fleet?.servers ?? []).map((s) => s.id)
    : allSites(fleet).map((s) => String(s.id));
}

function MetricChart({ config, ctx }: { config: ChartConfig; ctx: WidgetCtx }) {
  const metric = getMetric(config.scope, config.metric);
  const { data, error, isValidating } = useMetrics(
    config.scope,
    metric.key,
    ctx.range,
    config.targets.length ? config.targets : null,
  );
  if (error) return <WidgetEmpty>Couldn&apos;t load metrics.</WidgetEmpty>;
  if (!data) return <Loading />;
  // Entities with no samples at all in this range (offline, never connected) would only add legend noise.
  const withData = data.series.filter((s) => s.points.some(([, v]) => v !== null));
  if (!withData.length)
    return (
      <WidgetEmpty>
        No {config.scope === "server" ? "server" : "container"} data for this range yet.
      </WidgetEmpty>
    );
  return (
    <TimeSeriesChart
      series={withData}
      unit={metric.unit}
      range={ctx.range}
      style={config.style}
      colorFor={makeColorFor(entityIds(config.scope, ctx.fleet))}
      dimmed={isValidating && !data}
    />
  );
}

function TargetPicker({
  scope,
  value,
  onChange,
  ctx,
}: {
  scope: MetricScope;
  value: string[];
  onChange: (v: string[]) => void;
  ctx: WidgetCtx;
}) {
  const options =
    scope === "server"
      ? (ctx.fleet?.servers ?? []).map((s) => ({ id: s.id, label: s.name, sub: s.status }))
      : allSites(ctx.fleet).map((s) => ({ id: String(s.id), label: siteName(s), sub: s.server.name }));
  const all = value.length === 0;
  const toggle = (id: string) =>
    onChange(value.includes(id) ? value.filter((v) => v !== id) : [...value, id]);
  return (
    <div className="rounded-lg border border-line-strong">
      <label className="flex cursor-pointer items-center gap-2 border-b border-line px-3 py-2 text-sm">
        <input type="checkbox" checked={all} onChange={() => onChange([])} className="accent-[var(--accent)]" />
        <span className="text-fg">All {scope === "server" ? "servers" : "sites"}</span>
        <span className="ml-auto text-xs text-muted">includes ones added later</span>
      </label>
      <div className="max-h-48 overflow-y-auto">
        {options.length === 0 && <p className="px-3 py-2 text-sm text-muted">Nothing to pick yet.</p>}
        {options.map((o) => (
          <label key={o.id} className="flex cursor-pointer items-center gap-2 px-3 py-1.5 text-sm hover:bg-surface-2">
            <input
              type="checkbox"
              checked={!all && value.includes(o.id)}
              onChange={() => toggle(o.id)}
              className="accent-[var(--accent)]"
            />
            <span className="truncate text-fg-2">{o.label}</span>
            <span className="ml-auto truncate text-xs text-muted">{o.sub}</span>
          </label>
        ))}
      </div>
    </div>
  );
}

function TitleField({ value, onChange, placeholder }: { value?: string; onChange: (v: string) => void; placeholder: string }) {
  return (
    <Field label="Title" hint="Leave empty to use the automatic title.">
      {(id) => <Input id={id} value={value ?? ""} placeholder={placeholder} maxLength={80} onChange={(e) => onChange(e.target.value)} />}
    </Field>
  );
}

function ScopeField({ value, onChange }: { value: MetricScope; onChange: (v: MetricScope) => void }) {
  return (
    <Field label="Measure">
      {() => (
        <Segmented
          label="Measure"
          value={value}
          onChange={onChange}
          options={[
            { value: "server", label: "Servers" },
            { value: "site", label: "Sites (containers)" },
          ]}
        />
      )}
    </Field>
  );
}

function MetricField({ scope, value, onChange }: { scope: MetricScope; value: string; onChange: (v: string) => void }) {
  return (
    <Field label="Metric">
      {(id) => (
        <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
          {metricsFor(scope).map((m) => (
            <option key={m.key} value={m.key}>
              {m.label}
            </option>
          ))}
        </Select>
      )}
    </Field>
  );
}

function ChartEditor({ config, onChange, ctx }: { config: ChartConfig; onChange: (c: ChartConfig) => void; ctx: WidgetCtx }) {
  return (
    <div className="space-y-4">
      <TitleField value={config.title} onChange={(title) => onChange({ ...config, title })} placeholder={chartTitle(config)} />
      <ScopeField value={config.scope} onChange={(scope) => onChange({ ...config, scope, metric: "cpu_pct", targets: [] })} />
      <MetricField scope={config.scope} value={config.metric} onChange={(metric) => onChange({ ...config, metric })} />
      <Field label="Show">
        {() => <TargetPicker scope={config.scope} value={config.targets} onChange={(targets) => onChange({ ...config, targets })} ctx={ctx} />}
      </Field>
      <Field label="Chart style">
        {() => (
          <Segmented
            label="Chart style"
            value={config.style}
            onChange={(style) => onChange({ ...config, style })}
            options={[
              { value: "area", label: "Area" },
              { value: "line", label: "Line" },
            ]}
          />
        )}
      </Field>
    </div>
  );
}

function chartTitle(config: ChartConfig): string {
  const m = getMetric(config.scope, config.metric);
  const who = config.targets.length
    ? `${config.targets.length} ${config.scope === "server" ? "server" : "site"}${config.targets.length > 1 ? "s" : ""}`
    : config.scope === "server"
      ? "all servers"
      : "all sites";
  return `${m.label} · ${who}`;
}

/* ======================================================================= */
/* 3. Single stat                                                           */
/* ======================================================================= */

export interface StatConfig extends AnyConfig {
  title?: string;
  scope: MetricScope;
  target: string;
  metric: string;
  display: "number" | "gauge";
}

function currentValue(config: StatConfig, ctx: WidgetCtx): { value: number | null; name: string; status?: string } | null {
  if (config.scope === "server") {
    const s = ctx.fleet?.servers.find((x) => x.id === config.target) ?? ctx.fleet?.servers[0];
    if (!s) return null;
    const v = (s.last_metrics as Record<string, unknown> | null)?.[config.metric];
    return { value: isNum(v) ? v : null, name: s.name, status: s.status };
  }
  const sites = allSites(ctx.fleet);
  const site = sites.find((x) => String(x.id) === config.target) ?? sites[0];
  if (!site) return null;
  const v = (site.last_metrics as Record<string, unknown> | null | undefined)?.[config.metric];
  return { value: isNum(v) ? v : null, name: siteName(site), status: site.status };
}

function resolvedTarget(config: StatConfig, ctx: WidgetCtx): string | undefined {
  if (config.target) return config.target;
  return config.scope === "server" ? ctx.fleet?.servers[0]?.id : allSites(ctx.fleet).map((s) => String(s.id))[0];
}

function SingleStat({ config, ctx }: { config: StatConfig; ctx: WidgetCtx }) {
  const metric = getMetric(config.scope, config.metric);
  const target = resolvedTarget(config, ctx);
  const { data } = useMetrics(config.scope, metric.key, ctx.range, target ? [target] : ["__none__"]);
  if (!ctx.fleet) return <Loading />;
  const cur = currentValue({ ...config, target: target ?? "" }, ctx);
  if (!cur) return <WidgetEmpty>No {config.scope === "server" ? "servers" : "sites"} yet.</WidgetEmpty>;
  const points = data?.series[0]?.points ?? [];
  const stale = cur.status !== "online" && cur.status !== "active";

  if (config.display === "gauge" && metric.unit === "pct") {
    return (
      <div className="flex h-full items-center justify-center gap-4">
        <RingGauge pct={stale ? null : cur.value} size={112} />
        {stale && <StatusPill status={cur.status ?? "offline"} />}
      </div>
    );
  }
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-baseline gap-2">
        <span className="text-3xl font-semibold tabular-nums tracking-tight text-fg">
          {stale ? "—" : formatMetric(metric.unit, cur.value)}
        </span>
        {stale && <StatusPill status={cur.status ?? "offline"} />}
      </div>
      <div className="mt-2 min-h-0 flex-1">
        <Sparkline points={points} />
      </div>
    </div>
  );
}

function StatEditor({ config, onChange, ctx }: { config: StatConfig; onChange: (c: StatConfig) => void; ctx: WidgetCtx }) {
  const options =
    config.scope === "server"
      ? (ctx.fleet?.servers ?? []).map((s) => ({ id: s.id, label: s.name }))
      : allSites(ctx.fleet).map((s) => ({ id: String(s.id), label: `${siteName(s)} — ${s.server.name}` }));
  const isPct = getMetric(config.scope, config.metric).unit === "pct";
  return (
    <div className="space-y-4">
      <TitleField value={config.title} onChange={(title) => onChange({ ...config, title })} placeholder="Automatic" />
      <ScopeField value={config.scope} onChange={(scope) => onChange({ ...config, scope, target: "", metric: "cpu_pct" })} />
      <Field label={config.scope === "server" ? "Server" : "Site"}>
        {(id) => (
          <Select id={id} value={resolvedTarget(config, ctx) ?? ""} onChange={(e) => onChange({ ...config, target: e.target.value })}>
            {options.map((o) => (
              <option key={o.id} value={o.id}>
                {o.label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <MetricField scope={config.scope} value={config.metric} onChange={(metric) => onChange({ ...config, metric })} />
      <Field label="Display" hint={isPct ? undefined : "Gauge is available for percentage metrics."}>
        {() => (
          <Segmented
            label="Display"
            value={isPct ? config.display : "number"}
            onChange={(display) => onChange({ ...config, display })}
            options={[
              { value: "number", label: "Number + trend" },
              ...(isPct ? [{ value: "gauge" as const, label: "Gauge" }] : []),
            ]}
          />
        )}
      </Field>
    </div>
  );
}

/* ======================================================================= */
/* 4. Server list                                                           */
/* ======================================================================= */

function ServerListWidget({ ctx }: { ctx: WidgetCtx }) {
  if (!ctx.fleet) return <Loading />;
  const servers = ctx.fleet.servers;
  if (!servers.length)
    return (
      <WidgetEmpty action={ctx.me.role === "admin" ? <Link href="/servers/add" className="text-sm text-accent hover:underline">Add your first server</Link> : undefined}>
        No servers enrolled yet.
      </WidgetEmpty>
    );
  return (
    <ul className="-mx-1 divide-y divide-line">
      {servers.map((s) => {
        const m = s.last_metrics ?? {};
        return (
          <li key={s.id}>
            <Link href={`/servers/${s.id}`} className="grid grid-cols-1 gap-2 rounded-lg px-1 py-2.5 hover:bg-surface-2 sm:grid-cols-[minmax(0,12rem)_1fr]">
              <div className="flex min-w-0 items-center gap-2">
                <StatusDot status={s.status} />
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium text-fg">{s.name}</p>
                  <p className="truncate text-xs text-muted">
                    {s.status === "online" ? `${s.sites.filter((x) => x.status === "active").length} sites · up ${formatDuration(m.uptime_s)}` : `${s.status} · seen ${timeAgo(s.last_seen_at)}`}
                  </p>
                </div>
              </div>
              <div className={cn("space-y-1", s.status !== "online" && "opacity-40")}>
                <UsageBar label="CPU" pct={m.cpu_pct} />
                <UsageBar label="Memory" pct={m.mem_pct} />
                <UsageBar label="Disk" pct={m.disk_pct} />
              </div>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

/* ======================================================================= */
/* 5. Site status board                                                     */
/* ======================================================================= */

export interface SitesConfig extends AnyConfig {
  title?: string;
  server: string;
}

function siteState(s: FleetSite): string {
  if (s.status !== "active") return "inactive";
  if (s.health === "unhealthy") return "unhealthy";
  if (s.health === "starting") return "starting";
  return "active";
}

function SiteBoard({ config, ctx }: { config: SitesConfig; ctx: WidgetCtx }) {
  if (!ctx.fleet) return <Loading />;
  const sites = allSites(ctx.fleet).filter((s) => !config.server || s.server.id === config.server);
  if (!sites.length)
    return <WidgetEmpty>No sites discovered yet. Label a container with siteops.managed=true.</WidgetEmpty>;
  const order = { unhealthy: 0, inactive: 1, starting: 2, active: 3 } as Record<string, number>;
  sites.sort((a, b) => (order[siteState(a)] ?? 9) - (order[siteState(b)] ?? 9) || siteName(a).localeCompare(siteName(b)));
  return (
    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 2xl:grid-cols-3">
      {sites.map((s) => {
        const state = siteState(s);
        return (
          <Link
            key={s.id}
            href={`/sites/${s.id}`}
            className="flex min-w-0 items-center gap-2.5 rounded-lg border border-line bg-surface-2 px-3 py-2 hover:border-line-strong"
          >
            <StatusDot status={state} />
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium text-fg">{siteName(s)}</p>
              <p className="truncate text-xs text-muted">
                {s.server.name} · {state}
                {s.restart_count ? ` · ${s.restart_count} restarts` : ""}
              </p>
            </div>
            {s.status === "active" && isNum(s.last_metrics?.cpu_pct) && (
              <span className="shrink-0 text-xs tabular-nums text-fg-2">{formatMetric("pct", s.last_metrics?.cpu_pct)}</span>
            )}
          </Link>
        );
      })}
    </div>
  );
}

function SitesEditor({ config, onChange, ctx }: { config: SitesConfig; onChange: (c: SitesConfig) => void; ctx: WidgetCtx }) {
  return (
    <div className="space-y-4">
      <TitleField value={config.title} onChange={(title) => onChange({ ...config, title })} placeholder="Site status" />
      <Field label="Server">
        {(id) => (
          <Select id={id} value={config.server} onChange={(e) => onChange({ ...config, server: e.target.value })}>
            <option value="">All servers</option>
            {(ctx.fleet?.servers ?? []).map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </Select>
        )}
      </Field>
    </div>
  );
}

/* ======================================================================= */
/* 6. Top consumers                                                         */
/* ======================================================================= */

export interface TopConfig extends AnyConfig {
  title?: string;
  metric: string;
  limit: number;
}

function TopConsumers({ config, ctx }: { config: TopConfig; ctx: WidgetCtx }) {
  if (!ctx.fleet) return <Loading />;
  const metric = getMetric("site", config.metric);
  const rows = allSites(ctx.fleet)
    .filter((s) => s.status === "active")
    .map((s) => ({ s, v: (s.last_metrics as Record<string, unknown> | null | undefined)?.[metric.key] }))
    .filter((r): r is { s: (typeof r)["s"]; v: number } => isNum(r.v))
    .sort((a, b) => b.v - a.v)
    .slice(0, config.limit);
  if (!rows.length) return <WidgetEmpty>No container metrics yet.</WidgetEmpty>;
  const max = metric.unit === "pct" ? 100 : Math.max(...rows.map((r) => r.v)) || 1;
  return (
    <ol className="space-y-2.5">
      {rows.map(({ s, v }, i) => (
        <li key={s.id}>
          <Link href={`/sites/${s.id}`} className="group block">
            <div className="flex items-baseline justify-between gap-2 text-sm">
              <span className="truncate text-fg-2 group-hover:text-fg">
                <span className="mr-1.5 tabular-nums text-muted">{i + 1}</span>
                {siteName(s)}
              </span>
              <span className="shrink-0 font-medium tabular-nums text-fg">{formatMetric(metric.unit, v)}</span>
            </div>
            <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-surface-3">
              <div className="h-full rounded-full bg-[var(--series-1)]" style={{ width: `${Math.max(2, (v / max) * 100)}%` }} />
            </div>
          </Link>
        </li>
      ))}
    </ol>
  );
}

function TopEditor({ config, onChange }: { config: TopConfig; onChange: (c: TopConfig) => void }) {
  return (
    <div className="space-y-4">
      <TitleField value={config.title} onChange={(title) => onChange({ ...config, title })} placeholder="Automatic" />
      <Field label="Rank sites by">
        {(id) => (
          <Select id={id} value={config.metric} onChange={(e) => onChange({ ...config, metric: e.target.value })}>
            {SITE_METRICS.map((m) => (
              <option key={m.key} value={m.key}>
                {m.label}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label="How many">
        {() => (
          <Segmented
            label="How many"
            value={String(config.limit) as "5" | "10"}
            onChange={(v) => onChange({ ...config, limit: Number(v) })}
            options={[
              { value: "5", label: "Top 5" },
              { value: "10", label: "Top 10" },
            ]}
          />
        )}
      </Field>
    </div>
  );
}

/* ======================================================================= */
/* 7. Recent activity                                                       */
/* ======================================================================= */

function ActivityFeed({ ctx }: { ctx: WidgetCtx }) {
  const isAdmin = ctx.me.role === "admin";
  const { data, error } = useSWR<Paginated<AuditEntry>>(isAdmin ? "/api/audit/?page_size=15" : null, fetchJson, {
    refreshInterval: 30_000,
  });
  if (!isAdmin) return <WidgetEmpty>The activity feed is visible to admins only.</WidgetEmpty>;
  if (error) return <WidgetEmpty>Couldn&apos;t load activity.</WidgetEmpty>;
  if (!data) return <Loading />;
  if (!data.results.length) return <WidgetEmpty>No activity yet.</WidgetEmpty>;
  return (
    <ul className="space-y-2.5">
      {data.results.map((e) => (
        <li key={e.id} className="flex items-start gap-2.5 text-sm">
          <StatusDot status={e.result} className="mt-0.5" />
          <div className="min-w-0 flex-1">
            <p className="truncate text-fg-2">
              <span className="font-medium text-fg">{e.actor?.username ?? "system"}</span> {e.action.replace(/_/g, " ")}
            </p>
            {e.detail && <p className="truncate text-xs text-muted">{e.detail}</p>}
          </div>
          <span className="shrink-0 text-xs text-muted">{timeAgo(e.created_at)}</span>
        </li>
      ))}
      <li>
        <Link href="/audit" className="text-xs text-accent hover:underline">
          Open audit log
        </Link>
      </li>
    </ul>
  );
}

/* ======================================================================= */
/* registry                                                                 */
/* ======================================================================= */

export const WIDGETS: WidgetDef[] = [
  {
    type: "fleet-kpis",
    name: "Fleet overview",
    description: "Headline numbers: servers online, sites running, average load and what needs attention.",
    icon: LayoutGrid,
    size: { w: 12, h: 3, minW: 6, minH: 3, mobileH: 9 },
    defaultConfig: {},
    title: () => "Fleet overview",
    Component: ({ ctx }) => <FleetKpis ctx={ctx} />,
  },
  {
    type: "metric-chart",
    name: "Metric chart",
    description: "Any server or container metric over time — CPU, memory, disk, load, network, disk I/O.",
    icon: LineChartIcon,
    size: { w: 6, h: 7, minW: 3, minH: 5, mobileH: 7 },
    defaultConfig: { scope: "server", metric: "cpu_pct", targets: [], style: "area" } satisfies ChartConfig,
    title: (c) => (c as ChartConfig).title || chartTitle(c as ChartConfig),
    Component: ({ config, ctx }) => <MetricChart config={config as ChartConfig} ctx={ctx} />,
    Editor: ({ config, onChange, ctx }) => (
      <ChartEditor config={config as ChartConfig} onChange={onChange as (c: ChartConfig) => void} ctx={ctx} />
    ),
  },
  {
    type: "stat",
    name: "Single stat",
    description: "One number for one server or site, with a trend line or a gauge.",
    icon: Gauge,
    size: { w: 3, h: 4, minW: 2, minH: 3, mobileH: 4 },
    defaultConfig: { scope: "server", target: "", metric: "cpu_pct", display: "number" } satisfies StatConfig,
    title: (c, ctx) => {
      const cfg = c as StatConfig;
      if (cfg.title) return cfg.title;
      const cur = currentValue({ ...cfg, target: resolvedTarget(cfg, ctx) ?? "" }, ctx);
      return `${getMetric(cfg.scope, cfg.metric).short}${cur ? ` · ${cur.name}` : ""}`;
    },
    Component: ({ config, ctx }) => <SingleStat config={config as StatConfig} ctx={ctx} />,
    Editor: ({ config, onChange, ctx }) => (
      <StatEditor config={config as StatConfig} onChange={onChange as (c: StatConfig) => void} ctx={ctx} />
    ),
  },
  {
    type: "server-list",
    name: "Servers",
    description: "Every server with status, uptime and live CPU / memory / disk meters.",
    icon: Server,
    size: { w: 6, h: 7, minW: 4, minH: 4, mobileH: 8 },
    defaultConfig: {},
    title: () => "Servers",
    subtitle: (_c, ctx) => (ctx.fleet ? `${ctx.fleet.servers.length} enrolled` : undefined),
    Component: ({ ctx }) => <ServerListWidget ctx={ctx} />,
  },
  {
    type: "site-status",
    name: "Site status board",
    description: "All sites at a glance, problems first. Optionally limited to one server.",
    icon: Boxes,
    size: { w: 6, h: 7, minW: 3, minH: 4, mobileH: 8 },
    defaultConfig: { server: "" } satisfies SitesConfig,
    title: (c, ctx) => {
      const cfg = c as SitesConfig;
      if (cfg.title) return cfg.title;
      const s = ctx.fleet?.servers.find((x) => x.id === cfg.server);
      return s ? `Sites on ${s.name}` : "Site status";
    },
    Component: ({ config, ctx }) => <SiteBoard config={config as SitesConfig} ctx={ctx} />,
    Editor: ({ config, onChange, ctx }) => (
      <SitesEditor config={config as SitesConfig} onChange={onChange as (c: SitesConfig) => void} ctx={ctx} />
    ),
  },
  {
    type: "top-sites",
    name: "Top consumers",
    description: "Sites ranked by CPU, memory or network right now.",
    icon: BarChart3,
    size: { w: 4, h: 7, minW: 3, minH: 4, mobileH: 7 },
    defaultConfig: { metric: "cpu_pct", limit: 5 } satisfies TopConfig,
    title: (c) => (c as TopConfig).title || `Top sites by ${getMetric("site", (c as TopConfig).metric).short.toLowerCase()}`,
    Component: ({ config, ctx }) => <TopConsumers config={config as TopConfig} ctx={ctx} />,
    Editor: ({ config, onChange }) => <TopEditor config={config as TopConfig} onChange={onChange as (c: TopConfig) => void} />,
  },
  {
    type: "activity",
    name: "Recent activity",
    description: "Latest logins, restarts, deploys and terminal sessions from the audit log.",
    icon: ScrollText,
    size: { w: 4, h: 7, minW: 3, minH: 4, mobileH: 7 },
    defaultConfig: {},
    title: () => "Recent activity",
    Component: ({ ctx }) => <ActivityFeed ctx={ctx} />,
    adminOnly: true,
  },
];

export function getWidgetDef(type: string): WidgetDef | undefined {
  return WIDGETS.find((w) => w.type === type);
}

/** One-click presets shown at the top of "Add widget". */
export const PRESETS: { label: string; icon: ComponentType<{ className?: string }>; type: string; config: AnyConfig }[] = [
  { label: "CPU · all servers", icon: TrendingUp, type: "metric-chart", config: { scope: "server", metric: "cpu_pct", targets: [], style: "area" } },
  { label: "Memory · all servers", icon: TrendingUp, type: "metric-chart", config: { scope: "server", metric: "mem_pct", targets: [], style: "area" } },
  { label: "Disk usage · all servers", icon: TrendingUp, type: "metric-chart", config: { scope: "server", metric: "disk_pct", targets: [], style: "line" } },
  { label: "Load average", icon: Activity, type: "metric-chart", config: { scope: "server", metric: "load1", targets: [], style: "line" } },
  { label: "Network in", icon: Activity, type: "metric-chart", config: { scope: "server", metric: "net_rx_bps", targets: [], style: "area" } },
  { label: "Network out", icon: Activity, type: "metric-chart", config: { scope: "server", metric: "net_tx_bps", targets: [], style: "area" } },
  { label: "Container CPU", icon: Boxes, type: "metric-chart", config: { scope: "site", metric: "cpu_pct", targets: [], style: "line" } },
  { label: "Container memory", icon: Boxes, type: "metric-chart", config: { scope: "site", metric: "mem_bytes", targets: [], style: "line" } },
];

/** Starting layout for a brand-new dashboard. */
export function seedDashboard(me: Me): { widgets: { id: string; type: string; config: AnyConfig }[]; lg: { i: string; x: number; y: number; w: number; h: number }[] } {
  const items: { id: string; type: string; config: AnyConfig; x: number; y: number; w: number; h: number }[] = [
    { id: "kpis", type: "fleet-kpis", config: {}, x: 0, y: 0, w: 12, h: 3 },
    { id: "cpu", type: "metric-chart", config: PRESETS[0].config, x: 0, y: 3, w: 6, h: 7 },
    { id: "mem", type: "metric-chart", config: PRESETS[1].config, x: 6, y: 3, w: 6, h: 7 },
    { id: "servers", type: "server-list", config: {}, x: 0, y: 10, w: 8, h: 7 },
    { id: "top", type: "top-sites", config: { metric: "cpu_pct", limit: 5 }, x: 8, y: 10, w: 4, h: 7 },
    { id: "sites", type: "site-status", config: { server: "" }, x: 0, y: 17, w: me.role === "admin" ? 8 : 12, h: 7 },
    ...(me.role === "admin" ? [{ id: "activity", type: "activity", config: {}, x: 8, y: 17, w: 4, h: 7 }] : []),
    { id: "net", type: "metric-chart", config: PRESETS[4].config, x: 0, y: 24, w: 12, h: 6 },
  ];
  return {
    widgets: items.map(({ id, type, config }) => ({ id, type, config })),
    lg: items.map(({ id, x, y, w, h }) => ({ i: id, x, y, w, h })),
  };
}

