"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import useSWR from "swr";
import { ArrowLeft, ExternalLink, Trash2 } from "lucide-react";
import { apiFetch } from "@/lib/api";
import ActionButtons from "@/components/ActionButtons";
import LogViewer from "@/components/LogViewer";
import { MetricPanel, StatTile } from "@/components/MetricPanel";
import { Button, Card, CardHeader, EmptyState, ErrorNote, Field, Input, Modal, PageHeader, Segmented, Skeleton, StatusPill } from "@/components/ui";
import { formatBytes, formatDateTime, formatPct, formatRate, timeAgo } from "@/lib/format";
import { describeError, fetchJson, useFleet, useMe } from "@/lib/hooks";
import { TIME_RANGES } from "@/lib/metrics";
import type { SiteDetail, TimeRange } from "@/lib/types";

/** Admin-only: the public address used for the website and certificate checks. */
function DomainCard({ site, onSaved }: { site: SiteDetail; onSaved: () => Promise<unknown> }) {
  const [domain, setDomain] = useState(site.domain ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dirty = domain.trim().toLowerCase() !== (site.domain ?? "");

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/api/sites/${site.id}/`, { method: "PATCH", body: JSON.stringify({ domain: domain.trim() }) });
      if (!res.ok) {
        setError(await describeError(res));
        return;
      }
      await onSaved();
    } catch {
      setError("Can't reach the server.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader title="Website monitoring" subtitle="Checks https://<domain>/ every 2 minutes and its certificate hourly." />
      <form onSubmit={save} className="space-y-3 p-4">
        <Field label="Public domain" hint="Leave empty to turn the checks off. Also set by the container label siteops.domain.">
          {(id) => (
            <Input id={id} placeholder="app.example.com" autoCapitalize="none" autoCorrect="off" value={domain} onChange={(e) => setDomain(e.target.value)} />
          )}
        </Field>
        {error && <ErrorNote>{error}</ErrorNote>}
        <Button type="submit" variant="primary" size="sm" disabled={busy || !dirty}>
          {busy ? "Saving…" : "Save"}
        </Button>
      </form>
    </Card>
  );
}

export default function SiteDetailPage() {
  const { siteId } = useParams<{ siteId: string }>();
  const validId = /^\d+$/.test(siteId ?? "");
  const { data: me } = useMe();
  const { data: fleet } = useFleet();
  const { data: site, error, mutate } = useSWR<SiteDetail>(validId ? `/api/sites/${siteId}/` : null, fetchJson, {
    refreshInterval: 10_000,
  });
  const [range, setRange] = useState<TimeRange>("1h");
  const router = useRouter();
  const [removing, setRemoving] = useState(false);
  const [removeBusy, setRemoveBusy] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);

  async function removeSite() {
    setRemoveBusy(true);
    setRemoveError(null);
    try {
      const res = await apiFetch(`/api/sites/${siteId}/`, { method: "DELETE" });
      if (!res.ok) {
        setRemoveError(await describeError(res));
        return;
      }
      router.replace("/sites");
    } catch {
      setRemoveError("Can't reach the server.");
    } finally {
      setRemoveBusy(false);
    }
  }

  const back = (
    <Link href="/sites" className="inline-flex items-center gap-1 text-sm text-muted hover:text-fg">
      <ArrowLeft className="h-4 w-4" /> Sites
    </Link>
  );

  if (!validId || (error && !site))
    return (
      <>
        {back}
        <Card className="mt-4">
          <EmptyState title="Site not found" description="It may have been removed, or you followed an old link." />
        </Card>
      </>
    );
  if (!site) return <Skeleton className="h-64 w-full rounded-xl" />;

  const m = site.last_metrics ?? {};
  const serverStatus = fleet?.servers.find((s) => s.id === site.server_id)?.status;
  const serverDown = serverStatus !== undefined && serverStatus !== "online";
  // A site's own status is only as fresh as its server's last report.
  const running = site.status === "active" && !serverDown;
  const state = serverDown
    ? "server offline"
    : site.status !== "active"
      ? "inactive"
      : site.health === "unhealthy"
        ? "unhealthy"
        : site.health || "running";

  return (
    <>
      <PageHeader
        back={back}
        title={
          <span className="flex items-center gap-3">
            {site.display_name || site.container_name}
            <StatusPill status={serverDown ? "offline" : site.health === "unhealthy" ? "unhealthy" : site.status} label={state} />
          </span>
        }
        description={
          <>
            on{" "}
            <Link href={`/servers/${site.server_id}`} className="text-fg-2 hover:text-fg hover:underline">
              {site.server_name}
            </Link>
            {site.compose_project && <> · project {site.compose_project}</>} · container {site.container_name}
            {site.domain && (
              <>
                {" · "}
                <a href={`https://${site.domain}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-fg-2 hover:text-fg hover:underline">
                  {site.domain} <ExternalLink className="h-3 w-3" aria-hidden />
                </a>
              </>
            )}
          </>
        }
        actions={
          me?.role === "admin" &&
          site.status !== "active" && (
            <Button variant="ghost" onClick={() => setRemoving(true)}>
              <Trash2 className="h-4 w-4" /> Remove site
            </Button>
          )
        }
      />

      <Modal
        open={removing}
        onClose={() => !removeBusy && setRemoving(false)}
        title={`Remove ${site.display_name || site.container_name}?`}
        description="Deletes this site and its metric history from SiteOps. Nothing changes on the server; if the container starts again it is rediscovered."
        footer={
          <>
            <Button onClick={() => setRemoving(false)} disabled={removeBusy}>
              Cancel
            </Button>
            <Button variant="danger" onClick={removeSite} disabled={removeBusy}>
              {removeBusy ? "Removing…" : "Remove site"}
            </Button>
          </>
        }
      >
        {removeError ? <ErrorNote>{removeError}</ErrorNote> : <p className="text-sm text-fg-2">This can&apos;t be undone.</p>}
      </Modal>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatTile label="CPU" value={running ? formatPct(m.cpu_pct, 1) : "—"} />
        <StatTile
          label="Memory"
          value={running ? formatBytes(m.mem_bytes) : "—"}
          sub={m.mem_limit_bytes ? `${formatPct(m.mem_pct, 0)} of ${formatBytes(m.mem_limit_bytes)} limit` : undefined}
        />
        <StatTile label="Network" value={running ? formatRate(m.net_rx_bps) : "—"} sub={`out ${formatRate(m.net_tx_bps)}`} />
        <StatTile label="Restarts" value={site.restart_count ?? 0} sub={`seen ${timeAgo(site.last_seen_at)}`} />
      </div>

      <div className="mb-3 mt-6 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-medium text-fg-2">History</h2>
        <Segmented label="Time range" value={range} onChange={setRange} options={TIME_RANGES.map((r) => ({ value: r.value, label: r.label }))} />
      </div>
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        <MetricPanel scope="site" id={String(site.id)} metric="cpu_pct" range={range} />
        <MetricPanel scope="site" id={String(site.id)} metric="mem_bytes" range={range} />
        <MetricPanel scope="site" id={String(site.id)} metric="net_rx_bps" range={range} colorSlot={2} />
      </div>

      <div className="mt-6 grid gap-3 xl:grid-cols-3">
        <Card className="min-w-0 xl:col-span-2">
          <CardHeader title="Logs" subtitle="Live tail from the container" />
          <div className="p-4">
            <LogViewer serverId={site.server_id} containerName={site.container_name} />
          </div>
        </Card>
        <div className="space-y-3">
          {me?.role === "admin" && (
            <Card>
              <CardHeader title="Actions" subtitle="Admin only, re-confirms your password." />
              <div className="p-4">
                <ActionButtons
                  serverId={site.server_id}
                  container={site.container_name}
                  composeProject={site.compose_project || undefined}
                />
              </div>
            </Card>
          )}
          {me?.role === "admin" && <DomainCard key={site.domain ?? ""} site={site} onSaved={() => mutate()} />}
          <Card>
            <CardHeader title="Details" />
            <dl className="divide-y divide-line px-4 pb-2 pt-1 text-sm">
              {[
                ["Container", site.container_name],
                ["Compose project", site.compose_project || "—"],
                ["Public domain", site.domain || "not set"],
                ["Health check", site.health || "none"],
                ["First discovered", formatDateTime(site.created_at)],
                ["Last seen", formatDateTime(site.last_seen_at)],
              ].map(([k, v]) => (
                <div key={k} className="flex justify-between gap-4 py-2">
                  <dt className="text-muted">{k}</dt>
                  <dd className="truncate text-right text-fg-2">{v}</dd>
                </div>
              ))}
            </dl>
          </Card>
        </div>
      </div>
    </>
  );
}
