"use client";

import Link from "next/link";
import { useState } from "react";
import { useSWRConfig } from "swr";
import {
  BellOff,
  BellRing,
  Check,
  CheckCircle2,
  Cpu,
  Globe,
  HeartCrack,
  PackageX,
  ServerOff,
  ShieldAlert,
  type LucideIcon,
} from "lucide-react";
import { Button, Card, cn, EmptyState, ErrorNote, PageHeader, Segmented, Skeleton } from "@/components/ui";
import { apiFetch } from "@/lib/api";
import { formatDateTime, timeAgo } from "@/lib/format";
import { useAlerts, useMe, type AlertState } from "@/lib/hooks";
import type { AlertItem, AlertKind } from "@/lib/types";

const KIND: Record<AlertKind, { label: string; icon: LucideIcon }> = {
  server_stale: { label: "No heartbeat", icon: ServerOff },
  agent_disconnected: { label: "Agent disconnected", icon: ServerOff },
  resource_threshold: { label: "Resource usage", icon: Cpu },
  ssl_expiry: { label: "Certificate", icon: ShieldAlert },
  site_down: { label: "Container stopped", icon: PackageX },
  site_unhealthy: { label: "Unhealthy", icon: HeartCrack },
  site_http: { label: "Website down", icon: Globe },
};

function AlertRow({ alert, canAck, onAck }: { alert: AlertItem; canAck: boolean; onAck: (id: number) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const kind = KIND[alert.kind] ?? { label: alert.kind, icon: BellRing };
  const Icon = kind.icon;
  const open = !alert.resolved_at;

  return (
    <li className="flex gap-3 px-4 py-3.5">
      <span
        className={cn(
          "mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border",
          open ? "border-critical/40 bg-critical/10 text-critical" : "border-line bg-surface-2 text-muted",
        )}
      >
        <Icon className="h-4 w-4" aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <p className={cn("font-medium", open ? "text-fg" : "text-fg-2")}>{alert.title}</p>
          <span className="rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-muted">{kind.label}</span>
          {!open && (
            <span className="inline-flex items-center gap-1 text-xs text-good">
              <CheckCircle2 className="h-3.5 w-3.5" aria-hidden /> Resolved
            </span>
          )}
        </div>
        {alert.message && <p className="mt-0.5 text-sm text-muted">{alert.message}</p>}
        <p className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted">
          <span title={formatDateTime(alert.created_at)}>Started {timeAgo(alert.created_at)}</span>
          {alert.resolved_at && <span title={formatDateTime(alert.resolved_at)}>Cleared {timeAgo(alert.resolved_at)}</span>}
          {alert.site && (
            <Link href={`/sites/${alert.site}`} className="text-fg-2 hover:underline">
              {alert.site_name ?? "site"}
            </Link>
          )}
          {alert.server && (
            <Link href={`/servers/${alert.server}`} className="text-fg-2 hover:underline">
              {alert.server_name ?? "server"}
            </Link>
          )}
          {alert.acknowledged_at && <span>Acknowledged by {alert.acknowledged_by ?? "an admin"}</span>}
        </p>
      </div>
      {open && canAck && !alert.acknowledged_at && (
        <Button
          size="sm"
          className="shrink-0 self-start"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            await onAck(alert.id).finally(() => setBusy(false));
          }}
        >
          <Check className="h-3.5 w-3.5" /> Acknowledge
        </Button>
      )}
    </li>
  );
}

export default function AlertsPage() {
  const { data: me } = useMe();
  const [state, setState] = useState<AlertState>("open");
  const { data, error } = useAlerts(state);
  const { mutate } = useSWRConfig();
  const [ackError, setAckError] = useState<string | null>(null);

  async function acknowledge(id: number) {
    setAckError(null);
    const res = await apiFetch(`/api/alerts/${id}/ack/`, { method: "POST" }).catch(() => null);
    if (!res?.ok) setAckError("Couldn't acknowledge that alert.");
    await mutate((key) => typeof key === "string" && key.startsWith("/api/alerts/"));
  }

  return (
    <>
      <PageHeader
        title="Alerts"
        description="Servers, containers, websites and certificates that need attention."
        actions={
          <Segmented
            label="Show"
            value={state}
            onChange={setState}
            options={[
              { value: "open", label: data ? `Open (${data.open})` : "Open" },
              { value: "resolved", label: "Resolved" },
              { value: "all", label: "All" },
            ]}
          />
        }
      />

      {ackError && (
        <div className="mb-3">
          <ErrorNote>{ackError}</ErrorNote>
        </div>
      )}
      {error && !data && <ErrorNote>Couldn&apos;t load alerts.</ErrorNote>}
      {!data && !error && <Skeleton className="h-64 w-full rounded-xl" />}

      {data && (
        <Card className="overflow-hidden">
          {data.results.length === 0 ? (
            <EmptyState
              icon={state === "open" ? <CheckCircle2 className="h-8 w-8 text-good" /> : <BellOff className="h-8 w-8" />}
              title={state === "open" ? "All clear" : "Nothing here yet"}
              description={
                state === "open"
                  ? "No open alerts. You'll be notified here, and by push if you enabled it in Settings."
                  : "Alerts appear here once a check has flagged something."
              }
            />
          ) : (
            <ul className="divide-y divide-line">
              {data.results.map((alert) => (
                <AlertRow key={alert.id} alert={alert} canAck={me?.role === "admin"} onAck={acknowledge} />
              ))}
            </ul>
          )}
        </Card>
      )}
    </>
  );
}
