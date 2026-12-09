"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useSWRConfig } from "swr";
import { Check, Copy, KeyRound, Trash2, Unplug } from "lucide-react";
import { apiFetch } from "@/lib/api";
import type { ServerStatus } from "@/lib/types";
import { Button, Card, CardHeader, ErrorNote, Field, Input, Modal } from "./ui";

export const UNINSTALL_COMMAND =
  "sudo systemctl disable --now siteops-agent; " +
  "sudo rm -rf /opt/siteops-agent /etc/siteops-agent /var/lib/siteops-agent /etc/systemd/system/siteops-agent.service; " +
  "sudo systemctl daemon-reload";

type Mode = "disconnect" | "enroll" | "remove";

interface Props {
  server: { id: string; name: string; status: ServerStatus };
}

export function CommandBox({ command }: { command: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="overflow-hidden rounded-lg border border-line bg-[#0a0a09]">
      <pre className="overflow-x-auto whitespace-pre-wrap break-all p-3 font-mono text-xs leading-relaxed text-fg-2">
        <code>{command}</code>
      </pre>
      <div className="flex justify-end border-t border-line px-2 py-1.5">
        <Button
          size="sm"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(command);
              setCopied(true);
              setTimeout(() => setCopied(false), 2000);
            } catch {
              /* select manually */
            }
          }}
        >
          {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}

export default function ServerAdminPanel({ server }: Props) {
  const router = useRouter();
  const { mutate } = useSWRConfig();
  const [mode, setMode] = useState<Mode | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [needsReauth, setNeedsReauth] = useState(false);
  const [password, setPassword] = useState("");
  const [confirmName, setConfirmName] = useState("");
  const [installCommand, setInstallCommand] = useState<string | null>(null);
  const [disconnected, setDisconnected] = useState(false);

  const open = (m: Mode) => {
    setMode(m);
    setError(null);
    setNeedsReauth(false);
    setPassword("");
    setConfirmName("");
    setInstallCommand(null);
    setDisconnected(false);
  };

  const close = () => {
    if (busy) return;
    setMode(null);
  };

  async function request(): Promise<Response> {
    if (mode === "remove") return apiFetch(`/api/servers/${server.id}/`, { method: "DELETE" });
    return apiFetch(`/api/servers/${server.id}/${mode === "enroll" ? "enroll" : "disconnect"}/`, { method: "POST" });
  }

  async function submit(e?: FormEvent) {
    e?.preventDefault();
    if (!mode) return;
    setBusy(true);
    setError(null);
    try {
      if (needsReauth) {
        const r = await apiFetch("/api/accounts/reauth/", { method: "POST", body: JSON.stringify({ password }) });
        if (!r.ok) {
          setError("That password is not correct.");
          return;
        }
        setNeedsReauth(false);
        setPassword("");
      }
      const res = await request();
      if (res.status === 403) {
        const body = (await res.json().catch(() => ({}))) as { code?: string; detail?: string };
        if (body.code === "reauth_required") {
          setNeedsReauth(true);
          return;
        }
        setError(body.detail ?? "Only admins can do this.");
        return;
      }
      if (!res.ok) {
        setError(`Request failed (HTTP ${res.status}).`);
        return;
      }
      if (mode === "enroll") {
        const body = (await res.json()) as { install_command: string };
        setInstallCommand(body.install_command);
      } else if (mode === "remove") {
        // This page is about to 404; the servers list shows the uninstall command.
        await mutate("/api/sites/dashboard/");
        router.replace(`/servers?removed=${encodeURIComponent(server.name)}`);
        return;
      } else {
        setDisconnected(true);
      }
      void mutate("/api/sites/dashboard/");
    } catch {
      setError("Can't reach the control plane.");
    } finally {
      setBusy(false);
    }
  }

  const done = installCommand !== null || disconnected;
  const nameOk = confirmName.trim() === server.name;
  const canSubmit = !busy && (!needsReauth || password.length > 0) && (mode !== "remove" || nameOk);

  const titles: Record<Mode, string> = {
    disconnect: `Disconnect ${server.name}?`,
    enroll: `New install command for ${server.name}`,
    remove: `Remove ${server.name}?`,
  };

  return (
    <>
      <Card className="border-critical/30">
        <CardHeader title="Danger zone" subtitle="Admin only · asks for your password again" />
        <div className="space-y-3 p-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 text-sm">
              <p className="font-medium text-fg">Disconnect agent</p>
              <p className="text-xs text-muted">Drops the connection and revokes its key. History stays.</p>
            </div>
            <Button size="sm" onClick={() => open("disconnect")}>
              <Unplug className="h-3.5 w-3.5" /> Disconnect
            </Button>
          </div>
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 text-sm">
              <p className="font-medium text-fg">New install command</p>
              <p className="text-xs text-muted">Reconnect or reinstall the agent with a fresh one-time key.</p>
            </div>
            <Button size="sm" onClick={() => open("enroll")}>
              <KeyRound className="h-3.5 w-3.5" /> Generate
            </Button>
          </div>
          <div className="flex items-start justify-between gap-3 border-t border-line pt-3">
            <div className="min-w-0 text-sm">
              <p className="font-medium text-fg">Remove server</p>
              <p className="text-xs text-muted">Deletes it with its sites and metric history.</p>
            </div>
            <Button size="sm" variant="danger" onClick={() => open("remove")}>
              <Trash2 className="h-3.5 w-3.5" /> Remove
            </Button>
          </div>
        </div>
      </Card>

      <Modal
        open={mode !== null}
        onClose={close}
        title={mode ? titles[mode] : ""}
        footer={
          done ? (
            <Button variant="primary" onClick={close}>
              Done
            </Button>
          ) : (
            <>
              <Button variant="ghost" onClick={close} disabled={busy}>
                Cancel
              </Button>
              <Button
                variant={mode === "enroll" ? "primary" : "danger"}
                disabled={!canSubmit}
                onClick={() => void submit()}
              >
                {busy
                  ? "Working…"
                  : needsReauth
                    ? "Confirm"
                    : mode === "remove"
                      ? "Remove server"
                      : mode === "enroll"
                        ? "Generate command"
                        : "Disconnect"}
              </Button>
            </>
          )
        }
      >
        <form onSubmit={submit} className="space-y-4 text-sm">
          {mode === "disconnect" && !done && (
            <p className="text-fg-2">
              The agent on <span className="font-medium text-fg">{server.name}</span> is disconnected right away and
              its key is revoked, so it can&apos;t come back on its own. Sites, metrics and the audit log are kept. To
              connect it again later, use <span className="text-fg">New install command</span>.
            </p>
          )}
          {mode === "enroll" && !done && (
            <p className="text-fg-2">
              Creates a new one-time install command (valid 24 hours). The agent&apos;s current key stops working
              immediately, so a running agent is disconnected until you run the new command on the server.
            </p>
          )}
          {mode === "remove" && !done && (
            <>
              <div className="rounded-lg border border-critical/40 bg-critical/10 p-3 text-fg-2">
                <p className="font-medium text-fg">This can&apos;t be undone.</p>
                <ul className="mt-1.5 list-disc space-y-0.5 pl-4">
                  <li>The agent is disconnected and its key revoked.</li>
                  <li>The server, its sites, metric history and alerts are deleted.</li>
                  <li>The audit log and terminal session recordings are kept.</li>
                  <li>Nothing is changed on the server itself — uninstall the agent there afterwards.</li>
                </ul>
              </div>
              <Field label={<>Type <span className="font-mono text-fg">{server.name}</span> to confirm</>}>
                {(id) => (
                  <Input
                    id={id}
                    value={confirmName}
                    onChange={(e) => setConfirmName(e.target.value)}
                    autoComplete="off"
                    autoCapitalize="none"
                    spellCheck={false}
                  />
                )}
              </Field>
            </>
          )}

          {needsReauth && !done && (
            <Field label="Confirm your password" hint="Required for disconnecting, re-enrolling and removing servers.">
              {(id) => (
                <Input
                  id={id}
                  type="password"
                  autoComplete="current-password"
                  autoFocus
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              )}
            </Field>
          )}

          {error && <ErrorNote>{error}</ErrorNote>}

          {disconnected && (
            <p className="text-fg-2">
              <span className="font-medium text-fg">{server.name}</span> is disconnected. Its agent will keep
              retrying every few minutes and be refused until you generate a new install command.
            </p>
          )}
          {installCommand && (
            <>
              <p className="text-fg-2">Run this on the server as root. It&apos;s shown only once.</p>
              <CommandBox command={installCommand} />
            </>
          )}
          <button type="submit" hidden />
        </form>
      </Modal>
    </>
  );
}
