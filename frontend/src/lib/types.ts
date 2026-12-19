export type Role = "admin" | "viewer";

export interface Workspace {
  id: number;
  name: string;
}

export interface Me {
  id: number;
  username: string;
  email: string;
  role: Role;
  is_active: boolean;
  last_login: string | null;
  date_joined: string;
  two_factor_enabled: boolean;
  workspace: Workspace | null;
}

export type UserAccount = Me;

export type AlertKind =
  | "server_stale"
  | "agent_disconnected"
  | "resource_threshold"
  | "ssl_expiry"
  | "site_down"
  | "site_unhealthy"
  | "site_http";

export interface AlertItem {
  id: number;
  kind: AlertKind;
  title: string;
  message: string;
  server: string | null;
  server_name: string | null;
  site: number | null;
  site_name: string | null;
  created_at: string;
  resolved_at: string | null;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
}

export interface AlertsResponse {
  open: number;
  unacknowledged: number;
  results: AlertItem[];
}

export interface HostMetrics {
  cpu_pct?: number | null;
  mem_pct?: number | null;
  disk_pct?: number | null;
  load1?: number | null;
  load5?: number | null;
  load15?: number | null;
  mem_total_bytes?: number | null;
  mem_used_bytes?: number | null;
  disk_total_bytes?: number | null;
  disk_used_bytes?: number | null;
  net_rx_bps?: number | null;
  net_tx_bps?: number | null;
  disk_read_bps?: number | null;
  disk_write_bps?: number | null;
  uptime_s?: number | null;
  cpu_count?: number | null;
}

export interface ContainerMetrics {
  cpu_pct?: number | null;
  mem_pct?: number | null;
  mem_bytes?: number | null;
  mem_limit_bytes?: number | null;
  net_rx_bps?: number | null;
  net_tx_bps?: number | null;
}

export type ServerStatus = "pending" | "online" | "offline";
export type SiteStatus = "active" | "inactive";

export interface FleetSite {
  id: number;
  container_name: string;
  compose_project: string;
  display_name: string;
  domain?: string;
  status: SiteStatus;
  last_seen_at: string | null;
  last_metrics?: ContainerMetrics | null;
  health?: string;
  restart_count?: number;
}

export interface FleetServer {
  id: string;
  name: string;
  hostname: string;
  status: ServerStatus;
  last_seen_at: string | null;
  last_metrics: HostMetrics | null;
  sites: FleetSite[];
}

export interface FleetResponse {
  servers: FleetServer[];
}

export interface SiteDetail extends FleetSite {
  server_id: string;
  server_name: string;
  created_at: string;
}

export type MetricScope = "server" | "site";
export type TimeRange = "15m" | "1h" | "6h" | "24h" | "7d";

export interface MetricSeries {
  id: string;
  name: string;
  points: [number, number | null][];
}

export interface MetricsResponse {
  metric: string;
  range: TimeRange;
  step_seconds: number;
  from: string;
  to: string;
  series: MetricSeries[];
}

export interface AuditEntry {
  id: number;
  actor: { id: number | null; username: string } | null;
  action: string;
  server_id: string | null;
  site_id: number | null;
  result: string;
  detail: string;
  created_at: string;
}

export interface Paginated<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export interface DashboardWidget {
  id: string;
  type: string;
  config?: Record<string, unknown>;
}

export interface GridItem {
  i: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface SavedDashboard {
  id: number;
  name: string;
  is_default: boolean;
  widgets: DashboardWidget[];
  layouts: Record<string, GridItem[]>;
  updated_at: string;
}
