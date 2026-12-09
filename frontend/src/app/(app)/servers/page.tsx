"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { CommandBox, UNINSTALL_COMMAND } from "@/components/ServerAdminPanel";
import { Plus, Server, X } from "lucide-react";
import { UsageBar } from "@/components/charts";
import { Button, Card, EmptyState, ErrorNote, IconButton, PageHeader, Skeleton, StatusPill } from "@/components/ui";
import { formatDuration, formatRate, timeAgo } from "@/lib/format";
import { useFleet, useMe } from "@/lib/hooks";

export default function ServersPage() {
  const { data: me } = useMe();
  const { data, error } = useFleet();
  const isAdmin = me?.role === "admin";
  const removed = useSearchParams().get("removed");
  const [dismissed, setDismissed] = useState(false);

  return (
    <>
      <PageHeader
        title="Servers"
        description="Every machine running the SiteOps agent."
        actions={
          isAdmin && (
            <Link href="/servers/add">
              <Button variant="primary">
                <Plus className="h-4 w-4" /> Add server
              </Button>
            </Link>
          )
        }
      />

      {removed && !dismissed && (
        <Card className="mb-4 border-good/30 p-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 text-sm">
              <p className="font-medium text-fg">{removed} was removed from SiteOps.</p>
              <p className="mt-0.5 text-muted">
                Its agent is disconnected and can&apos;t reconnect. To uninstall it from that machine, run:
              </p>
            </div>
            <IconButton label="Dismiss" onClick={() => setDismissed(true)}>
              <X className="h-4 w-4" />
            </IconButton>
          </div>
          <div className="mt-3">
            <CommandBox command={UNINSTALL_COMMAND} />
          </div>
        </Card>
      )}

      {error && !data && <ErrorNote>Couldn&apos;t load servers.</ErrorNote>}
      {!data && !error && (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-48 rounded-xl" />
          ))}
        </div>
      )}

      {data && data.servers.length === 0 && (
        <Card>
          <EmptyState
            icon={<Server className="h-8 w-8" />}
            title="No servers yet"
            description="Add a server, run the one-line install command on it, and it shows up here within seconds."
            action={
              isAdmin && (
                <Link href="/servers/add">
                  <Button variant="primary">
                    <Plus className="h-4 w-4" /> Add server
                  </Button>
                </Link>
              )
            }
          />
        </Card>
      )}

      {data && data.servers.length > 0 && (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {data.servers.map((s) => {
            const m = s.last_metrics ?? {};
            const online = s.status === "online";
            const running = s.sites.filter((x) => x.status === "active").length;
            return (
              <Link key={s.id} href={`/servers/${s.id}`} className="group">
                <Card className="h-full p-4 transition-colors group-hover:border-line-strong">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <h2 className="truncate font-medium text-fg">{s.name}</h2>
                      <p className="truncate text-xs text-muted">{s.hostname || "hostname unknown"}</p>
                    </div>
                    <StatusPill status={s.status} />
                  </div>
                  <div className={online ? "mt-4 space-y-1.5" : "mt-4 space-y-1.5 opacity-40"}>
                    <UsageBar label="CPU" pct={m.cpu_pct} />
                    <UsageBar label="Memory" pct={m.mem_pct} />
                    <UsageBar label="Disk" pct={m.disk_pct} />
                  </div>
                  <dl className="mt-4 grid grid-cols-3 gap-2 border-t border-line pt-3 text-xs">
                    <div>
                      <dt className="text-muted">Sites</dt>
                      <dd className="mt-0.5 tabular-nums text-fg">
                        {running}/{s.sites.length}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-muted">{online ? "Uptime" : "Last seen"}</dt>
                      <dd className="mt-0.5 tabular-nums text-fg">{online ? formatDuration(m.uptime_s) : timeAgo(s.last_seen_at)}</dd>
                    </div>
                    <div>
                      <dt className="text-muted">Net in</dt>
                      <dd className="mt-0.5 truncate tabular-nums text-fg">{online ? formatRate(m.net_rx_bps) : "—"}</dd>
                    </div>
                  </dl>
                </Card>
              </Link>
            );
          })}
        </div>
      )}
    </>
  );
}
