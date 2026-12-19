"use client";

import { useState, type FormEvent } from "react";
import { useSWRConfig } from "swr";
import { BellRing, Building2, KeyRound, ShieldCheck, ShieldOff, UserRound } from "lucide-react";
import PushSubscribeButton from "@/components/PushSubscribeButton";
import { useStepUp } from "@/components/StepUp";
import { Button, Card, ErrorNote, Field, Input, PageHeader, StatusPill } from "@/components/ui";
import { apiFetch } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { describeError, useMe } from "@/lib/hooks";
import type { Me } from "@/lib/types";

function Section({
  icon,
  title,
  description,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  description: string;
  children: React.ReactNode;
}) {
  return (
    <Card className="p-5">
      <div className="flex items-start gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-surface-3 text-fg-2">{icon}</span>
        <div className="min-w-0">
          <h2 className="font-medium text-fg">{title}</h2>
          <p className="mt-0.5 text-sm text-muted">{description}</p>
        </div>
      </div>
      <div className="mt-4">{children}</div>
    </Card>
  );
}

function SuccessNote({ children }: { children: React.ReactNode }) {
  return (
    <p role="status" className="rounded-lg border border-good/40 bg-good/10 px-3 py-2 text-sm text-fg">
      {children}
    </p>
  );
}

function PasswordForm() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setDone(false);
    if (next !== confirm) {
      setError("The new passwords don't match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch("/api/accounts/password/", {
        method: "POST",
        body: JSON.stringify({ current_password: current, new_password: next }),
      });
      if (!res.ok) {
        setError(await describeError(res));
        return;
      }
      setCurrent("");
      setNext("");
      setConfirm("");
      setDone(true);
    } catch {
      setError("Can't reach the server.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid max-w-md gap-3">
      <Field label="Current password">
        {(id) => <Input id={id} type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />}
      </Field>
      <Field label="New password" hint="At least 8 characters, not a common password.">
        {(id) => <Input id={id} type="password" autoComplete="new-password" required minLength={8} value={next} onChange={(e) => setNext(e.target.value)} />}
      </Field>
      <Field label="Repeat new password">
        {(id) => <Input id={id} type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} />}
      </Field>
      {error && <ErrorNote>{error}</ErrorNote>}
      {done && <SuccessNote>Password changed. Your other sessions were signed out.</SuccessNote>}
      <div>
        <Button type="submit" variant="primary" disabled={busy}>
          {busy ? "Saving…" : "Change password"}
        </Button>
      </div>
    </form>
  );
}

interface Setup {
  otpauth_url: string;
  secret: string;
  qr_svg: string;
}

function TwoFactor({ enabled, onChange }: { enabled: boolean; onChange: () => Promise<unknown> }) {
  const { run, modal } = useStepUp();
  const [setup, setSetup] = useState<Setup | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function call(path: string, body?: unknown): Promise<Response | null> {
    setBusy(true);
    setError(null);
    try {
      const res = await run(() => apiFetch(path, { method: "POST", body: body ? JSON.stringify(body) : undefined }));
      if (res && !res.ok) {
        setError(await describeError(res));
        return null;
      }
      return res;
    } catch {
      setError("Can't reach the server.");
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function begin() {
    const res = await call("/api/accounts/2fa/setup/");
    if (res) setSetup((await res.json()) as Setup);
  }

  async function verify(e: FormEvent) {
    e.preventDefault();
    const res = await call("/api/accounts/2fa/verify/", { token: code.trim() });
    if (res) {
      setSetup(null);
      setCode("");
      await onChange();
    }
  }

  async function disable() {
    const res = await call("/api/accounts/2fa/disable/");
    if (res) await onChange();
  }

  return (
    <div className="space-y-4">
      {modal}
      <div className="flex flex-wrap items-center gap-3">
        <StatusPill status={enabled ? "active" : "inactive"} label={enabled ? "Enabled" : "Not enabled"} tone={enabled ? "good" : "warning"} />
        {!setup && !enabled && (
          <Button variant="primary" onClick={begin} disabled={busy}>
            <ShieldCheck className="h-4 w-4" /> Set up two-factor
          </Button>
        )}
        {!setup && enabled && (
          <>
            <Button onClick={begin} disabled={busy}>
              Replace authenticator
            </Button>
            <Button variant="ghost" onClick={disable} disabled={busy}>
              <ShieldOff className="h-4 w-4" /> Turn off
            </Button>
          </>
        )}
      </div>

      {setup && (
        <form onSubmit={verify} className="grid gap-4 rounded-xl border border-line bg-surface-2 p-4 sm:grid-cols-[auto_1fr]">
          {setup.qr_svg ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              alt="QR code for your authenticator app"
              className="h-44 w-44 rounded-lg bg-white p-2"
              src={`data:image/svg+xml;utf8,${encodeURIComponent(setup.qr_svg)}`}
            />
          ) : (
            <div className="hidden sm:block" />
          )}
          <div className="min-w-0 space-y-3">
            <p className="text-sm text-fg-2">
              1. Scan the code with an authenticator app (Google Authenticator, 1Password, Authy…), or enter this key by hand:
            </p>
            <code className="block break-all rounded-lg border border-line bg-[#0a0a09] px-3 py-2 font-mono text-xs text-fg-2">{setup.secret}</code>
            <Field label="2. Enter the 6-digit code it shows">
              {(id) => (
                <Input
                  id={id}
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  pattern="[0-9]*"
                  maxLength={8}
                  required
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  className="max-w-40 text-center tracking-[0.3em]"
                />
              )}
            </Field>
            <div className="flex gap-2">
              <Button type="submit" variant="primary" disabled={busy || !code.trim()}>
                {busy ? "Checking…" : "Turn on"}
              </Button>
              <Button
                onClick={() => {
                  setSetup(null);
                  setCode("");
                  setError(null);
                }}
                disabled={busy}
              >
                Cancel
              </Button>
            </div>
          </div>
        </form>
      )}
      {error && <ErrorNote>{error}</ErrorNote>}
    </div>
  );
}

function WorkspaceForm({ me, onChange }: { me: Me; onChange: () => Promise<unknown> }) {
  const current = me.workspace?.name ?? "";
  const [name, setName] = useState(current);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const { run, modal } = useStepUp();

  if (me.role !== "admin") {
    return <p className="text-sm text-fg">{current || "—"}</p>;
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaved(false);
    setBusy(true);
    try {
      const res = await run(() =>
        apiFetch("/api/accounts/workspace/", { method: "PATCH", body: JSON.stringify({ name: name.trim() }) }),
      );
      if (!res) return;
      if (!res.ok) {
        setError(await describeError(res));
        return;
      }
      setSaved(true);
      await onChange();
    } catch {
      setError("Can't reach SiteOps. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  const unchanged = name.trim() === current || !name.trim();
  return (
    <form onSubmit={submit} className="space-y-3">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
        <div className="flex-1">
          <Field label="Workspace name">
            {(id) => (
              <Input
                id={id}
                value={name}
                maxLength={100}
                onChange={(e) => {
                  setName(e.target.value);
                  setSaved(false);
                }}
              />
            )}
          </Field>
        </div>
        <Button type="submit" disabled={busy || unchanged}>
          {busy ? "Saving…" : "Save name"}
        </Button>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
      {saved && <SuccessNote>Workspace renamed.</SuccessNote>}
      {modal}
    </form>
  );
}

export default function SettingsPage() {
  const { data: me } = useMe();
  const { mutate } = useSWRConfig();
  if (!me) return null;

  return (
    <>
      <PageHeader title="Settings" description="Your account, sign-in security and notifications." />
      <div className="grid max-w-3xl gap-4">
        <Section icon={<UserRound className="h-4 w-4" />} title="Account" description="Who you are signed in as.">
          <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
            {[
              ["Username", me.username],
              ["Role", me.role === "admin" ? "Admin: can change things" : "Viewer: read-only"],
              ["Email", me.email || "—"],
              ["Member since", formatDateTime(me.date_joined)],
            ].map(([k, v]) => (
              <div key={k}>
                <dt className="text-xs text-muted">{k}</dt>
                <dd className="mt-0.5 text-fg">{v}</dd>
              </div>
            ))}
          </dl>
        </Section>

        <Section
          icon={<Building2 className="h-4 w-4" />}
          title="Workspace"
          description={
            me.role === "admin"
              ? "Your team's own space: its servers, sites, alerts and people are visible only here."
              : "The team space you belong to. Only admins can rename it."
          }
        >
          <WorkspaceForm me={me} onChange={() => mutate("/api/accounts/me/")} />
        </Section>

        <Section
          icon={<ShieldCheck className="h-4 w-4" />}
          title="Two-factor authentication"
          description={
            me.role === "admin"
              ? "Strongly recommended: an admin session can open a root shell on every server."
              : "Adds a code from your phone to every sign-in."
          }
        >
          <TwoFactor enabled={me.two_factor_enabled} onChange={() => mutate("/api/accounts/me/")} />
        </Section>

        <Section icon={<KeyRound className="h-4 w-4" />} title="Password" description="Changing it signs out your other devices.">
          <PasswordForm />
        </Section>

        <Section
          icon={<BellRing className="h-4 w-4" />}
          title="Push notifications"
          description="Get alerts on this device when a server, container or website has a problem."
        >
          <PushSubscribeButton />
        </Section>
      </div>
    </>
  );
}
