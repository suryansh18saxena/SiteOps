"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";
import { ArrowLeft, Check, Copy, Plus } from "lucide-react";
import { Button, Card, ErrorNote, Field, Input, PageHeader } from "@/components/ui";

import { apiFetch } from "@/lib/api";

type AddServerResponse = {
  server: { id: string; name: string; status: string };
  enrollment_token: string;
  install_command: string;
  agent_ws_path: string;
};

function errorMessage(status: number, body: unknown): string {
  if (status === 403) return "You need the admin role (and to be signed in) to add a server.";
  if (body && typeof body === "object") {
    const data = body as Record<string, unknown>;
    if (Array.isArray(data.name) && data.name.length > 0) return String(data.name[0]);
    if (typeof data.detail === "string") return data.detail;
  }
  return `Could not add the server (HTTP ${status}).`;
}

export default function Page() {
  const [name, setName] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<AddServerResponse | null>(null);
  const [copied, setCopied] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    setCopied(false);
    try {
      const res = await apiFetch("/api/servers/", {
        method: "POST",
        body: JSON.stringify({ name: name.trim() }),
      });
      const body: unknown = await res.json().catch(() => null);
      if (!res.ok) {
        setError(errorMessage(res.status, body));
        return;
      }
      setResult(body as AddServerResponse);
      setName("");
    } catch {
      setError("Could not reach the control plane. Check your connection and try again.");
    } finally {
      setSubmitting(false);
    }
  }

  async function copyCommand() {
    if (!result) return;
    try {
      await navigator.clipboard.writeText(result.install_command);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("Copy failed. Select the command and copy it manually.");
    }
  }

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        back={
          <Link href="/servers" className="inline-flex items-center gap-1 text-sm text-muted hover:text-fg">
            <ArrowLeft className="h-4 w-4" /> Servers
          </Link>
        }
        title="Add a server"
        description="Name it, then run the generated command on the server. It connects out to SiteOps — no ports to open."
      />

      <Card className="p-5">
        <ol className="mb-5 grid gap-3 text-sm sm:grid-cols-3">
          {["Name the server", "Paste one command on it", "Its containers appear here"].map((step, i) => (
            <li key={step} className="flex items-center gap-2 text-fg-2">
              <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-surface-3 text-xs font-semibold text-fg">
                {i + 1}
              </span>
              {step}
            </li>
          ))}
        </ol>
        <form onSubmit={onSubmit} className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <div className="flex-1">
            <Field label="Server name">
              {(id) => (
                <Input
                  id={id}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  maxLength={100}
                  required
                  placeholder="e.g. prod-web-1"
                />
              )}
            </Field>
          </div>
          <Button type="submit" variant="primary" disabled={submitting || name.trim() === ""}>
            <Plus className="h-4 w-4" />
            {submitting ? "Adding…" : "Add server"}
          </Button>
        </form>
        {error && (
          <div className="mt-4" role="alert">
            <ErrorNote>{error}</ErrorNote>
          </div>
        )}
      </Card>

      {result && (
        <Card className="mt-4 p-5" >
          <section aria-live="polite">
            <h2 className="text-base font-semibold text-fg">Install the agent on {result.server.name}</h2>
            <p className="mt-1 text-sm text-muted">
              Paste this on the server, as root or a user with sudo. The enrollment token inside is single-use, expires in 24 hours and is shown
              only once — copy it now.
            </p>
            <div className="mt-4 overflow-hidden rounded-lg border border-line bg-[#0a0a09]">
              <pre className="overflow-x-auto p-4 font-mono text-[13px] leading-relaxed text-fg-2">
                <code>{result.install_command}</code>
              </pre>
              <div className="flex items-center justify-between gap-2 border-t border-line px-3 py-2">
                <span className="text-xs text-muted">Installs anything missing. Running containers are not touched.</span>
                <Button size="sm" onClick={copyCommand}>
                  {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                  {copied ? "Copied" : "Copy"}
                </Button>
              </div>
            </div>
            <p className="mt-4 text-sm text-muted">
              The server shows as <span className="text-warning">pending</span> until the agent connects for the first time.{" "}
              <Link href="/servers" className="text-accent hover:underline">
                Go to servers
              </Link>
            </p>
          </section>
        </Card>
      )}
    </div>
  );
}
