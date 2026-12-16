"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { ArrowLeft, SquareTerminal } from "lucide-react";
import ActionButtons from "@/components/ActionButtons";
import ServerAdminPanel from "@/components/ServerAdminPanel";
import { MetricPanel, StatTile } from "@/components/MetricPanel";
import { Button, Card, CardHeader, EmptyState, PageHeader, Segmented, Skeleton, StatusDot, StatusPill } from "@/components/ui";
import { formatBytes, formatDuration, formatNumber, formatPct, formatRate, timeAgo } from "@/lib/format";
import { useFleet, useMe } from "@/lib/hooks";
import { TIME_RANGES } from "@/lib/metrics";
import type { TimeRange } from "@/lib/types";

const PANELS: { metric: string; style: "area" | "line" }[] = [
  { metric: "cpu_pct", style: "area" },
  { metric: "mem_pct", style: "area" },
  { metric: "load1", style: "line" },
  { metric: "disk_pct", style: "line" },
  { metric: "net_rx_bps", style: "area" },
  { metric: "net_tx_bps", style: "area" },
  { metric: "disk_read_bps", style: "line" },
  { metric: "disk_write_bps", style: "line" },
];

export default function ServerDetailPage() {
  const { serverId } = useParams<{ serverId: string }>();
  const { data: me } = useMe();
  const { data, error } = useFleet();
  const [range, setRange] = useState<TimeRange>("1h");
  const server = data?.servers.find((s) => s.id === serverId);
  const isAdmin = me?.role === "admin";

  const back = (
    <Link href="/servers" className="inline-flex items-center gap-1 text-sm text-muted hover:text-fg">
      <ArrowLeft className="h-4 w-4" /> Servers
    </Link>
  );

  if (!data && !error) return <Skeleton className="h-64 w-full rounded-xl" />;
  if (!server)
    return (
      <>
        {back}
        <Card className="mt-4">
          <EmptyState title="Server not found" description="It may have been removed, or you followed an old link." />
        </Card>
      </>
    );

  const m = server.last_metrics ?? {};
  const online = server.status === "online";

  return (
    <>
      <PageHeader
        back={back}
        title={
          <span className="flex items-center gap-3">
            {server.name}
            <StatusPill status={server.status} />
          </span>
        }
        description={`${server.hostname || "hostname unknown"} · ${online ? `up ${formatDuration(m.uptime_s)}` : `last seen ${timeAgo(server.last_seen_at)}`}${m.cpu_count ? ` · ${m.cpu_count} vCPU` : ""}`}
        actions={
          isAdmin &&
          online && (
            <Link href={`/terminal/${server.id}`}>
              <Button>
                <SquareTerminal className="h-4 w-4" /> Terminal
              </Button>
            </Link>
          )
        }
      />

      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <StatTile label="CPU" value={online ? formatPct(m.cpu_pct, 1) : "—"} sub={m.cpu_count ? `${m.cpu_count} cores` : undefined} />
        <StatTile label="Memory" value={online ? formatPct(m.mem_pct, 1) : "—"} sub={`${formatBytes(m.mem_used_bytes)} of ${formatBytes(m.mem_total_bytes)}`} />
        <StatTile label="Disk /" value={online ? formatPct(m.disk_pct, 1) : "—"} sub={`${formatBytes(m.disk_used_bytes)} of ${formatBytes(m.disk_total_bytes)}`} />
        <StatTile label="Load" value={online ? formatNumber(m.load1) : "—"} sub={`5m ${formatNumber(m.load5)} · 15m ${formatNumber(m.load15)}`} />
        <StatTile label="Network in" value={online ? formatRate(m.net_rx_bps) : "—"} sub={`out ${formatRate(m.net_tx_bps)}`} />
        <StatTile label="Disk I/O" value={online ? formatRate(m.disk_read_bps) : "—"} sub={`write ${formatRate(m.disk_write_bps)}`} />
      </div>

      <div className="mb-3 mt-6 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-medium text-fg-2">History</h2>
        <Segmented label="Time range" value={range} onChange={setRange} options={TIME_RANGES.map((r) => ({ value: r.value, label: r.label }))} />
      </div>
      <div className="grid gap-3 md:grid-cols-2 2xl:grid-cols-4">
        {PANELS.map((p, i) => (
          <MetricPanel key={p.metric} scope="server" id={server.id} metric={p.metric} range={range} style={p.style} colorSlot={i < 4 ? 0 : 2} />
        ))}
      </div>

      <div className="mt-6 grid gap-3 xl:grid-cols-3">
        <Card className="xl:col-span-2">
          <CardHeader title="Sites on this server" subtitle={`${server.sites.length} discovered`} />
          {server.sites.length === 0 ? (
            <EmptyState title="No sites yet" description="Running containers appear here on their own. If some are missing, get a new install command below and run it to update the agent." />
          ) : (
            <div className="overflow-x-auto px-2 pb-2 pt-2">
              <table className="w-full min-w-[520px] text-sm">
                <thead>
                  <tr className="text-left text-xs text-muted">
                    <th className="px-2 py-2 font-medium">Site</th>
                    <th className="px-2 py-2 font-medium">Status</th>
                    <th className="px-2 py-2 text-right font-medium">CPU</th>
                    <th className="px-2 py-2 text-right font-medium">Memory</th>
                    <th className="px-2 py-2 text-right font-medium">Restarts</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {server.sites.map((s) => (
                    <tr key={s.id} className="hover:bg-surface-2">
                      <td className="px-2 py-2">
                        <Link href={`/sites/${s.id}`} className="flex items-center gap-2 font-medium text-fg hover:underline">
                          <StatusDot status={s.health === "unhealthy" ? "unhealthy" : s.status} />
                          {s.display_name || s.container_name}
                        </Link>
                      </td>
                      <td className="px-2 py-2 text-fg-2">{s.health ? `${s.status} · ${s.health}` : s.status}</td>
                      <td className="px-2 py-2 text-right tabular-nums text-fg-2">{formatPct(s.last_metrics?.cpu_pct, 1)}</td>
                      <td className="px-2 py-2 text-right tabular-nums text-fg-2">{formatBytes(s.last_metrics?.mem_bytes)}</td>
                      <td className="px-2 py-2 text-right tabular-nums text-fg-2">{s.restart_count ?? 0}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
        {isAdmin && (
          <div className="space-y-3">
            {online && (
              <Card>
                <CardHeader title="Server actions" subtitle="Admin only, re-confirms your password." />
                <div className="p-4">
                  <ActionButtons serverId={server.id} />
                </div>
              </Card>
            )}
            <ServerAdminPanel server={server} />
          </div>
        )}
      </div>
    </>
  );
}
