"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { Boxes, Search } from "lucide-react";
import { Card, EmptyState, Input, PageHeader, Segmented, Skeleton, StatusDot } from "@/components/ui";
import { formatBytes, formatPct, formatRate, timeAgo } from "@/lib/format";
import { useFleet } from "@/lib/hooks";

type Filter = "all" | "problems" | "running";

export default function SitesPage() {
  const { data } = useFleet();
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");

  const rows = useMemo(() => {
    const all = (data?.servers ?? []).flatMap((server) => server.sites.map((site) => ({ site, server })));
    const needle = q.trim().toLowerCase();
    return all
      .filter(({ site, server }) => {
        const problem = site.status !== "active" || site.health === "unhealthy" || server.status !== "online";
        if (filter === "problems" && !problem) return false;
        if (filter === "running" && site.status !== "active") return false;
        if (!needle) return true;
        return [site.display_name, site.container_name, site.compose_project, server.name].some((v) => v?.toLowerCase().includes(needle));
      })
      .sort((a, b) => (a.site.display_name || a.site.container_name).localeCompare(b.site.display_name || b.site.container_name));
  }, [data, q, filter]);

  return (
    <>
      <PageHeader title="Sites" description="Every container running on your servers, discovered automatically." />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <div className="relative w-full sm:w-72">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search sites, projects, servers" className="pl-9" aria-label="Search sites" />
        </div>
        <Segmented
          label="Filter"
          value={filter}
          onChange={setFilter}
          options={[
            { value: "all", label: "All" },
            { value: "running", label: "Running" },
            { value: "problems", label: "Problems" },
          ]}
        />
      </div>

      {!data ? (
        <Skeleton className="h-64 w-full rounded-xl" />
      ) : rows.length === 0 ? (
        <Card>
          <EmptyState
            icon={<Boxes className="h-8 w-8" />}
            title={q || filter !== "all" ? "No sites match" : "No sites discovered yet"}
            description={q || filter !== "all" ? "Try a different search or filter." : "Containers running on a connected server appear here on their own. If a server is connected but empty, run its install command again to update the agent."}
          />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-sm">
              <thead className="border-b border-line bg-surface-2/50">
                <tr className="text-left text-xs text-muted">
                  <th className="px-4 py-2.5 font-medium">Site</th>
                  <th className="px-4 py-2.5 font-medium">Server</th>
                  <th className="px-4 py-2.5 font-medium">State</th>
                  <th className="px-4 py-2.5 text-right font-medium">CPU</th>
                  <th className="px-4 py-2.5 text-right font-medium">Memory</th>
                  <th className="px-4 py-2.5 text-right font-medium">Net in</th>
                  <th className="px-4 py-2.5 text-right font-medium">Last seen</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {rows.map(({ site, server }) => {
                  const state = site.status !== "active" ? "inactive" : site.health === "unhealthy" ? "unhealthy" : "active";
                  return (
                    <tr key={site.id} className="hover:bg-surface-2">
                      <td className="px-4 py-2.5">
                        <Link href={`/sites/${site.id}`} className="flex items-center gap-2 font-medium text-fg hover:underline">
                          <StatusDot status={state} />
                          <span className="truncate">{site.display_name || site.container_name}</span>
                        </Link>
                        {site.compose_project && <p className="ml-6 text-xs text-muted">{site.compose_project}</p>}
                      </td>
                      <td className="px-4 py-2.5">
                        <Link href={`/servers/${server.id}`} className="text-fg-2 hover:text-fg">
                          {server.name}
                        </Link>
                      </td>
                      <td className="px-4 py-2.5 capitalize text-fg-2">{state}</td>
                      <td className="px-4 py-2.5 text-right tabular-nums text-fg-2">{formatPct(site.last_metrics?.cpu_pct, 1)}</td>
                      <td className="px-4 py-2.5 text-right tabular-nums text-fg-2">{formatBytes(site.last_metrics?.mem_bytes)}</td>
                      <td className="px-4 py-2.5 text-right tabular-nums text-fg-2">{formatRate(site.last_metrics?.net_rx_bps)}</td>
                      <td className="px-4 py-2.5 text-right text-muted">{timeAgo(site.last_seen_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </>
  );
}
