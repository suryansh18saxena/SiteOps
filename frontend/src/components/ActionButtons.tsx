"use client";

// Standalone one-click action buttons (restart / redeploy / nginx reload /
// rollback) for the `actions` backend app. Not wired into any page yet per
// CONTRACTS.md's frontend route ownership (sitesapp owns sites/[siteId]) --
// that page can drop this in with:
//
//   <ActionButtons serverId={site.server_id} container={site.container_name}
//                  composeProject={site.compose_project} />
//
// Buttons whose required target prop is missing are simply not rendered.
// Every action asks for confirmation first. If the backend answers
// 403 {code: "reauth_required"} (step-up re-auth, owned by accounts), the
// component asks for the password, calls POST /api/accounts/reauth/ and
// retries the action once.

import { useState } from "react";
import { apiFetch } from "@/lib/api";

export interface ActionResult {
  ok: boolean;
  output?: string;
  error?: string;
  code?: string;
}

export interface ActionButtonsProps {
  serverId: string;
  /** Container name; enables "Restart". */
  container?: string;
  /** Compose project; enables "Redeploy" and "Rollback". */
  composeProject?: string;
  /** Show the nginx reload button (server-wide). Default true. */
  showNginxReload?: boolean;
  /** Called after every finished attempt, successful or not. */
  onResult?: (action: ActionKind, result: ActionResult) => void;
  className?: string;
}

export type ActionKind = "restart" | "deploy" | "nginx-reload" | "rollback";

interface PendingAction {
  kind: ActionKind;
  label: string;
  body: Record<string, string>;
}

interface Status {
  kind: ActionKind;
  label: string;
  result: ActionResult;
}

const TAG_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;

async function readBody(res: Response): Promise<Record<string, unknown>> {
  try {
    const parsed: unknown = await res.json();
    return parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

function toResult(res: Response, body: Record<string, unknown>): ActionResult {
  const error =
    (typeof body.error === "string" && body.error) ||
    (typeof body.detail === "string" && body.detail) ||
    "";
  return {
    ok: res.ok && body.ok === true,
    output: typeof body.output === "string" ? body.output : "",
    error: error || (res.ok ? "" : `Request failed (${res.status})`),
    code: typeof body.code === "string" ? body.code : undefined,
  };
}

export default function ActionButtons({
  serverId,
  container,
  composeProject,
  showNginxReload = true,
  onResult,
  className,
}: ActionButtonsProps) {
  const [confirming, setConfirming] = useState<PendingAction | null>(null);
  const [reauthFor, setReauthFor] = useState<PendingAction | null>(null);
  const [running, setRunning] = useState<ActionKind | null>(null);
  const [status, setStatus] = useState<Status | null>(null);
  const [rollbackOpen, setRollbackOpen] = useState(false);
  const [targetTag, setTargetTag] = useState("");
  const [password, setPassword] = useState("");
  const [reauthError, setReauthError] = useState("");

  const busy = running !== null;
  const tagValid = TAG_PATTERN.test(targetTag);

  async function run(action: PendingAction, allowReauth = true) {
    setConfirming(null);
    setRunning(action.kind);
    setStatus(null);
    let result: ActionResult;
    try {
      const res = await apiFetch(`/api/actions/${action.kind}/`, {
        method: "POST",
        body: JSON.stringify({ server_id: serverId, ...action.body }),
      });
      const body = await readBody(res);
      if (res.status === 403 && body.code === "reauth_required" && allowReauth) {
        setRunning(null);
        setReauthError("");
        setPassword("");
        setReauthFor(action);
        return;
      }
      result = toResult(res, body);
    } catch {
      result = { ok: false, error: "Could not reach the control plane." };
    }
    setRunning(null);
    setStatus({ kind: action.kind, label: action.label, result });
    if (result.ok && action.kind === "rollback") {
      setRollbackOpen(false);
      setTargetTag("");
    }
    onResult?.(action.kind, result);
  }

  async function submitReauth(event: React.FormEvent) {
    event.preventDefault();
    if (!reauthFor || !password) return;
    const action = reauthFor;
    setRunning(action.kind);
    setReauthError("");
    try {
      const res = await apiFetch("/api/accounts/reauth/", {
        method: "POST",
        body: JSON.stringify({ password }),
      });
      if (!res.ok) {
        setRunning(null);
        setReauthError("Re-authentication failed. Check your password and try again.");
        return;
      }
    } catch {
      setRunning(null);
      setReauthError("Could not reach the control plane.");
      return;
    }
    setPassword("");
    setReauthFor(null);
    await run(action, false);
  }

  const buttonClass =
    "inline-flex h-9 items-center justify-center gap-1.5 rounded-lg border border-line-strong bg-surface-2 px-3.5 text-sm font-medium text-fg transition-colors hover:bg-surface-3 disabled:cursor-not-allowed disabled:opacity-50";
  const dangerClass =
    "inline-flex h-9 items-center justify-center rounded-lg bg-critical px-3.5 text-sm font-medium text-white transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50";
  const inputClass =
    "h-9 w-full rounded-lg border border-line-strong bg-surface-2 px-3 text-sm text-fg placeholder:text-muted outline-none focus:border-accent";

  return (
    <div className={className}>
      <div className="flex flex-wrap gap-2">
        {container && (
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            onClick={() =>
              setConfirming({ kind: "restart", label: `Restart ${container}`, body: { container } })
            }
          >
            {running === "restart" ? "Restarting…" : "Restart"}
          </button>
        )}
        {composeProject && (
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            onClick={() =>
              setConfirming({
                kind: "deploy",
                label: `Pull and redeploy ${composeProject}`,
                body: { compose_project: composeProject },
              })
            }
          >
            {running === "deploy" ? "Deploying…" : "Redeploy"}
          </button>
        )}
        {showNginxReload && (
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            onClick={() => setConfirming({ kind: "nginx-reload", label: "Reload nginx", body: {} })}
          >
            {running === "nginx-reload" ? "Reloading…" : "Reload nginx"}
          </button>
        )}
        {composeProject && (
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            aria-expanded={rollbackOpen}
            onClick={() => setRollbackOpen((open) => !open)}
          >
            {running === "rollback" ? "Rolling back…" : "Rollback…"}
          </button>
        )}
      </div>

      {rollbackOpen && composeProject && (
        <form
          className="mt-3 flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!tagValid) return;
            setConfirming({
              kind: "rollback",
              label: `Roll ${composeProject} back to ${targetTag}`,
              body: { compose_project: composeProject, target_tag: targetTag },
            });
          }}
        >
          <label className="flex flex-col gap-1 text-sm">
            <span>Target tag</span>
            <input
              className={inputClass}
              value={targetTag}
              onChange={(event) => setTargetTag(event.target.value.trim())}
              placeholder="v1.2.3"
              autoComplete="off"
              spellCheck={false}
            />
          </label>
          <button type="submit" className={buttonClass} disabled={busy || !tagValid}>
            Roll back
          </button>
          {targetTag && !tagValid && (
            <p className="w-full text-sm text-critical">
              Tags may only contain letters, digits, dots, underscores and hyphens.
            </p>
          )}
        </form>
      )}

      {confirming && (
        <div
          role="alertdialog"
          aria-label="Confirm action"
          className="mt-3 rounded-lg border border-warning/50 bg-warning/5 p-3 text-sm"
        >
          <p className="mb-2">{confirming.label}?</p>
          <div className="flex gap-2">
            <button type="button" className={dangerClass} onClick={() => run(confirming)}>
              Confirm
            </button>
            <button type="button" className={buttonClass} onClick={() => setConfirming(null)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {reauthFor && (
        <form
          className="mt-3 flex flex-wrap items-end gap-2 rounded-lg border border-warning/50 bg-warning/5 p-3 text-sm"
          onSubmit={submitReauth}
        >
          <label className="flex flex-col gap-1">
            <span>Confirm your password to {reauthFor.label.toLowerCase()}</span>
            <input
              className={inputClass}
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete="current-password"
              autoFocus
            />
          </label>
          <button type="submit" className={dangerClass} disabled={busy || !password}>
            Continue
          </button>
          <button
            type="button"
            className={buttonClass}
            onClick={() => {
              setReauthFor(null);
              setPassword("");
            }}
          >
            Cancel
          </button>
          {reauthError && <p className="w-full text-critical">{reauthError}</p>}
        </form>
      )}

      <div aria-live="polite">
        {status && (
          <div
            className={`mt-3 rounded-lg border p-3 text-sm ${
              status.result.ok ? "border-good/50 bg-good/5" : "border-critical/50 bg-critical/5"
            }`}
          >
            <p className="font-medium">
              {status.label}: {status.result.ok ? "done" : status.result.error || "failed"}
            </p>
            {status.result.output && (
              <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap text-xs">
                {status.result.output}
              </pre>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
