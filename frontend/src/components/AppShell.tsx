"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";
import {
  Activity,
  AlertTriangle,
  Bell,
  Boxes,
  ChevronRight,
  LayoutDashboard,
  LogOut,
  ScrollText,
  Server,
  Settings,
  ShieldCheck,
  User,
  Users,
} from "lucide-react";
import { apiFetch } from "@/lib/api";
import { isAuthError, useAlerts, useFleet, useMe } from "@/lib/hooks";
import { cn, Menu, MenuItem } from "./ui";

// `primary` items are the mobile bottom tabs; the rest live in the sidebar (desktop)
// and the account menu (mobile).
const NAV = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard, primary: true },
  { href: "/servers", label: "Servers", icon: Server, primary: true },
  { href: "/sites", label: "Sites", icon: Boxes, primary: true },
  { href: "/alerts", label: "Alerts", icon: Bell, primary: true },
  { href: "/audit", label: "Audit log", icon: ScrollText, adminOnly: true },
  { href: "/users", label: "Users", icon: Users, adminOnly: true },
  { href: "/settings", label: "Settings", icon: Settings },
];

function CountBadge({ count, className }: { count: number; className?: string }) {
  if (count <= 0) return null;
  return (
    <span
      className={cn(
        "inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-critical px-1 text-[10px] font-semibold leading-none text-white",
        className,
      )}
      aria-label={`${count} open alert${count === 1 ? "" : "s"}`}
    >
      {count > 99 ? "99+" : count}
    </span>
  );
}

/** Shown on every page while something is wrong and nobody has acknowledged it. */
function AlertStrip({ count, latest }: { count: number; latest?: string }) {
  return (
    <Link
      href="/alerts"
      className="mb-4 flex items-center gap-3 rounded-xl border border-critical/40 bg-critical/10 px-3.5 py-2.5 text-sm transition-colors hover:bg-critical/15"
    >
      <AlertTriangle className="h-4 w-4 shrink-0 text-critical" aria-hidden />
      <span className="min-w-0 flex-1 truncate text-fg">
        <span className="font-medium">
          {count} open alert{count === 1 ? "" : "s"}
        </span>
        {latest && <span className="text-fg-2"> · {latest}</span>}
      </span>
      <span className="flex shrink-0 items-center text-fg-2">
        View <ChevronRight className="h-4 w-4" aria-hidden />
      </span>
    </Link>
  );
}

function isActive(pathname: string, href: string) {
  return pathname === href || pathname.startsWith(`${href}/`);
}

function Logo() {
  return (
    <Link href="/dashboard" className="flex items-center gap-2 font-semibold tracking-tight text-fg">
      <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-accent text-white">
        <Activity className="h-4 w-4" aria-hidden />
      </span>
      SiteOps
    </Link>
  );
}

function FleetPulse() {
  const { data } = useFleet();
  if (!data) return null;
  const online = data.servers.filter((s) => s.status === "online").length;
  const total = data.servers.length;
  const down = total - online;
  return (
    <div className="rounded-lg border border-line bg-surface-2 px-3 py-2 text-xs">
      <p className="text-muted">Fleet</p>
      <p className="mt-0.5 font-medium text-fg">
        {online}/{total} servers online
      </p>
      {down > 0 && <p className="mt-0.5 text-warning">{down} need attention</p>}
    </div>
  );
}

export default function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { data: me, error } = useMe();
  const { data: alerts } = useAlerts("open");
  const unauthenticated = isAuthError(error);

  useEffect(() => {
    if (unauthenticated) router.replace(`/login?next=${encodeURIComponent(pathname)}`);
  }, [unauthenticated, router, pathname]);

  async function logout() {
    await apiFetch("/api/accounts/logout/", { method: "POST" }).catch(() => null);
    router.replace("/login");
  }

  if (!me) {
    return (
      <div className="flex min-h-dvh items-center justify-center text-sm text-muted">
        {error && !unauthenticated ? "Can't reach the control plane. Retrying…" : "Loading…"}
      </div>
    );
  }

  const nav = NAV.filter((n) => !n.adminOnly || me.role === "admin");
  const tabs = nav.filter((n) => n.primary);
  const secondary = nav.filter((n) => !n.primary);
  const unacknowledged = alerts?.unacknowledged ?? 0;
  const badgeFor = (href: string) => (href === "/alerts" ? (alerts?.open ?? 0) : 0);

  const userMenu = (
    <Menu
      trigger={(p) => (
        <button
          type="button"
          {...p}
          className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm text-fg-2 hover:bg-surface-2"
        >
          <span className="flex h-7 w-7 items-center justify-center rounded-full bg-surface-3 text-xs font-semibold uppercase text-fg">
            {me.username.slice(0, 1)}
          </span>
          <span className="hidden min-w-0 flex-1 lg:block">
            <span className="block truncate text-fg">{me.username}</span>
            <span className="block text-xs capitalize text-muted">{me.role}</span>
          </span>
        </button>
      )}
      align="right"
    >
      {(close) => (
        <>
          <div className="px-2.5 py-2 text-xs text-muted">
            <span className="flex items-center gap-1.5">
              {me.role === "admin" ? <ShieldCheck className="h-3.5 w-3.5" /> : <User className="h-3.5 w-3.5" />}
              Signed in as <span className="text-fg">{me.username}</span>
            </span>
            {me.workspace && <span className="mt-1 block truncate">Workspace: {me.workspace.name}</span>}
          </div>
          <div className="lg:hidden">
            {secondary.map(({ href, label, icon: Icon }) => (
              <MenuItem
                key={href}
                icon={<Icon className="h-4 w-4" />}
                active={isActive(pathname, href)}
                onClick={() => {
                  close();
                  router.push(href);
                }}
              >
                {label}
              </MenuItem>
            ))}
          </div>
          <MenuItem
            icon={<LogOut className="h-4 w-4" />}
            onClick={() => {
              close();
              logout();
            }}
          >
            Sign out
          </MenuItem>
        </>
      )}
    </Menu>
  );

  return (
    <div className="min-h-dvh lg:pl-60">
      {/* desktop sidebar */}
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-60 flex-col border-r border-line bg-surface lg:flex">
        <div className="flex h-14 items-center px-4">
          <Logo />
        </div>
        {me.workspace && (
          <div className="mx-4 mb-2 truncate rounded-lg border border-line px-2.5 py-1.5 text-xs text-fg-2" title="Workspace">
            {me.workspace.name}
          </div>
        )}
        <nav className="flex-1 space-y-0.5 px-2 py-2" aria-label="Main">
          {nav.map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              className={cn(
                "flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm transition-colors",
                isActive(pathname, href) ? "bg-surface-3 text-fg" : "text-fg-2 hover:bg-surface-2 hover:text-fg",
              )}
            >
              <Icon className="h-4 w-4" aria-hidden />
              <span className="flex-1">{label}</span>
              <CountBadge count={badgeFor(href)} />
            </Link>
          ))}
        </nav>
        <div className="space-y-2 border-t border-line p-3">
          <FleetPulse />
          {userMenu}
        </div>
      </aside>

      {/* mobile top bar */}
      <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-line bg-page/85 px-4 pt-[env(safe-area-inset-top)] backdrop-blur lg:hidden">
        <Logo />
        <div className="w-10">{userMenu}</div>
      </header>

      <main className="mx-auto w-full max-w-[1600px] px-4 pb-24 pt-5 sm:px-6 lg:px-8 lg:pb-10 lg:pt-7">
        {unacknowledged > 0 && !isActive(pathname, "/alerts") && (
          <AlertStrip count={unacknowledged} latest={alerts?.results.find((a) => !a.acknowledged_at)?.title} />
        )}
        {children}
      </main>

      {/* mobile bottom tabs */}
      <nav
        aria-label="Main"
        className="fixed inset-x-0 bottom-0 z-30 grid border-t border-line bg-surface/95 pb-[env(safe-area-inset-bottom)] backdrop-blur lg:hidden"
        style={{ gridTemplateColumns: `repeat(${tabs.length}, minmax(0, 1fr))` }}
      >
        {tabs.map(({ href, label, icon: Icon }) => (
          <Link
            key={href}
            href={href}
            className={cn(
              "flex flex-col items-center gap-0.5 py-2 text-[11px] font-medium transition-colors",
              isActive(pathname, href) ? "text-fg" : "text-muted",
            )}
          >
            <span className="relative">
              <Icon className={cn("h-5 w-5", isActive(pathname, href) && "text-accent")} aria-hidden />
              <CountBadge count={badgeFor(href)} className="absolute -right-2.5 -top-1.5" />
            </span>
            {label}
          </Link>
        ))}
      </nav>
    </div>
  );
}
