"use client";

import useSWR from "swr";
import { apiFetch } from "./api";
import { TIME_RANGES } from "./metrics";
import type { AlertsResponse, FleetResponse, Me, MetricScope, MetricsResponse, TimeRange } from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    public body: unknown,
  ) {
    super(`API ${status}`);
  }
}

export async function fetchJson<T>(path: string): Promise<T> {
  const res = await apiFetch(path);
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, body);
  return body as T;
}

export function isAuthError(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 401 || err.status === 403);
}

export function useMe() {
  return useSWR<Me>("/api/accounts/me/", fetchJson, {
    revalidateOnFocus: false,
    shouldRetryOnError: (err: unknown) => !isAuthError(err),
  });
}

/** Servers + their sites + latest metrics. One shared, deduped poll for every widget. */
export function useFleet() {
  return useSWR<FleetResponse>("/api/sites/dashboard/", fetchJson, {
    refreshInterval: 10_000,
    keepPreviousData: true,
  });
}

export function metricsKey(
  scope: MetricScope,
  metric: string,
  range: TimeRange,
  ids: string[] | null,
): string {
  const params = new URLSearchParams({ metric, range });
  for (const id of ids ?? []) params.append(scope, id);
  return `/api/${scope === "server" ? "servers" : "sites"}/metrics/?${params.toString()}`;
}

export function useMetrics(scope: MetricScope, metric: string, range: TimeRange, ids: string[] | null) {
  const refreshInterval = TIME_RANGES.find((r) => r.value === range)?.refreshMs ?? 60_000;
  return useSWR<MetricsResponse>(metricsKey(scope, metric, range, ids), fetchJson, {
    refreshInterval,
    keepPreviousData: true,
  });
}

export type AlertState = "open" | "resolved" | "all";

/** Alerts raised by the periodic checks. The "open" list also feeds the nav badge. */
export function useAlerts(state: AlertState = "open") {
  return useSWR<AlertsResponse>(`/api/alerts/?state=${state}`, fetchJson, {
    refreshInterval: 30_000,
    keepPreviousData: true,
  });
}

/** Human-readable message from a failed API response (DRF `detail` or field errors). */
export async function describeError(res: Response): Promise<string> {
  const body: unknown = await res.json().catch(() => null);
  if (res.status === 429) return "Too many attempts. Wait a minute and try again.";
  if (body && typeof body === "object") {
    const record = body as Record<string, unknown>;
    if (typeof record.detail === "string") return record.detail;
    const parts = Object.values(record)
      .flat()
      .filter((v): v is string => typeof v === "string");
    if (parts.length) return parts.join(" ");
  }
  return `Request failed (HTTP ${res.status}).`;
}
