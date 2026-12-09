"use client";

import Link from "next/link";
import { useMemo, useState, type FormEvent } from "react";
import useSWR from "swr";
import { ChevronLeft, ChevronRight, ScrollText, X } from "lucide-react";
import { Button, Card, EmptyState, ErrorNote, Input, PageHeader, Skeleton, StatusPill } from "@/components/ui";
import { formatDateTime, timeAgo } from "@/lib/format";
import { fetchJson, useFleet, useMe } from "@/lib/hooks";
import type { AuditEntry, Paginated } from "@/lib/types";

const PAGE_SIZE = 50;
const EMPTY = { action: "", user: "", server: "" };

export default function AuditPage() {
  const { data: me } = useMe();
  const { data: fleet } = useFleet();
  const [page, setPage] = useState(1);
  const [draft, setDraft] = useState(EMPTY);
  const [filters, setFilters] = useState(EMPTY);
  const isAdmin = me?.role === "admin";

  const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
  for (const [k, v] of Object.entries(filters)) if (v) params.set(k, v);
  const { data, error, isValidating } = useSWR<Paginated<AuditEntry>>(
    isAdmin ? `/api/audit/?${params.toString()}` : null,
    fetchJson,
    { keepPreviousData: true, refreshInterval: 30_000 },
  );

  const serverNames = useMemo(() => new Map((fleet?.servers ?? []).map((s) => [s.id, s.name])), [fleet]);
  const siteNames = useMemo(
    () => new Map((fleet?.servers ?? []).flatMap((s) => s.sites.map((x) => [x.id, x.display_name || x.container_name] as const))),
    [fleet],
  );

  if (me && !isAdmin)
    return (
      <Card>
        <EmptyState
          icon={<ScrollText className="h-8 w-8" />}
          title="Admins only"
          description="The audit log is only visible to admin users."
          action={
            <Link href="/dashboard">
              <Button>Back to dashboard</Button>
            </Link>
          }
        />
      </Card>
    );

  const apply = (e: FormEvent) => {
    e.preventDefault();
    setPage(1);
    setFilters({ action: draft.action.trim(), user: draft.user.trim(), server: draft.server.trim() });
  };
  const clear = () => {
    setDraft(EMPTY);
    setFilters(EMPTY);
    setPage(1);
  };
  const hasFilters = Boolean(filters.action || filters.user || filters.server);
  const totalPages = data ? Math.max(1, Math.ceil(data.count / PAGE_SIZE)) : 1;

  return (
    <>
      <PageHeader title="Audit log" description="Every login, action and terminal session — append-only." />

      <form onSubmit={apply} className="mb-4 grid gap-2 sm:grid-cols-[1fr_1fr_1fr_auto]">
        <Input placeholder="Action, e.g. restart_container" aria-label="Filter by action" value={draft.action} onChange={(e) => setDraft({ ...draft, action: e.target.value })} />
        <Input placeholder="User" aria-label="Filter by user" value={draft.user} onChange={(e) => setDraft({ ...draft, user: e.target.value })} />
        <select
          aria-label="Filter by server"
          value={draft.server}
          onChange={(e) => setDraft({ ...draft, server: e.target.value })}
          className="h-9 rounded-lg border border-line-strong bg-surface-2 px-3 text-sm text-fg outline-none focus:border-accent"
        >
          <option value="">All servers</option>
          {(fleet?.servers ?? []).map((s) => (
            <option key={s.id} value={s.id}>
              {s.name}
            </option>
          ))}
        </select>
        <div className="flex gap-2">
          <Button type="submit" variant="primary">
            Apply
          </Button>
          {hasFilters && (
            <Button variant="ghost" onClick={clear}>
              <X className="h-4 w-4" /> Clear
            </Button>
          )}
        </div>
      </form>

      {error && !data && <ErrorNote>Couldn&apos;t load the audit log.</ErrorNote>}
      {!data && !error && <Skeleton className="h-96 w-full rounded-xl" />}

      {data && (
        <Card className={isValidating ? "overflow-hidden opacity-80 transition-opacity" : "overflow-hidden"}>
          {data.results.length === 0 ? (
            <EmptyState title={hasFilters ? "No entries match these filters" : "No activity yet"} />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[760px] text-sm">
                <thead className="border-b border-line bg-surface-2/50">
                  <tr className="text-left text-xs text-muted">
                    <th className="px-4 py-2.5 font-medium">When</th>
                    <th className="px-4 py-2.5 font-medium">Who</th>
                    <th className="px-4 py-2.5 font-medium">Action</th>
                    <th className="px-4 py-2.5 font-medium">Target</th>
                    <th className="px-4 py-2.5 font-medium">Result</th>
                    <th className="px-4 py-2.5 font-medium">Detail</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {data.results.map((e) => (
                    <tr key={e.id} className="align-top hover:bg-surface-2">
                      <td className="whitespace-nowrap px-4 py-2.5 text-fg-2" title={formatDateTime(e.created_at)}>
                        {timeAgo(e.created_at)}
                      </td>
                      <td className="px-4 py-2.5 text-fg">{e.actor?.username ?? <span className="text-muted">system</span>}</td>
                      <td className="px-4 py-2.5 font-mono text-xs text-fg-2">{e.action}</td>
                      <td className="px-4 py-2.5 text-fg-2">
                        {e.site_id ? (
                          <Link href={`/sites/${e.site_id}`} className="hover:underline">
                            {siteNames.get(e.site_id) ?? `site ${e.site_id}`}
                          </Link>
                        ) : e.server_id ? (
                          <Link href={`/servers/${e.server_id}`} className="hover:underline">
                            {serverNames.get(e.server_id) ?? e.server_id.slice(0, 8)}
                          </Link>
                        ) : (
                          <span className="text-muted">—</span>
                        )}
                      </td>
                      <td className="px-4 py-2.5">
                        <StatusPill status={e.result} />
                      </td>
                      <td className="max-w-xs truncate px-4 py-2.5 text-muted" title={e.detail}>
                        {e.detail || "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="flex items-center justify-between border-t border-line px-4 py-2.5 text-xs text-muted">
            <span>
              {data.count} entr{data.count === 1 ? "y" : "ies"} · page {page} of {totalPages}
            </span>
            <div className="flex gap-1">
              <Button size="sm" variant="ghost" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                <ChevronLeft className="h-4 w-4" /> Newer
              </Button>
              <Button size="sm" variant="ghost" disabled={page >= totalPages} onClick={() => setPage((p) => p + 1)}>
                Older <ChevronRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        </Card>
      )}
    </>
  );
}
