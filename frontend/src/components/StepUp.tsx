"use client";

import { useCallback, useRef, useState, type FormEvent } from "react";
import { apiFetch } from "@/lib/api";
import { Button, ErrorNote, Field, Input, Modal } from "./ui";

/**
 * Step-up re-authentication for sensitive requests.
 *
 *   const { run, modal } = useStepUp();
 *   const res = await run(() => apiFetch(...));   // null = the user cancelled
 *   ...render {modal} once in the component.
 *
 * When the API answers 403 `reauth_required`, the user is asked for their password
 * and the request is retried once.
 */
export function useStepUp() {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const settle = useRef<((ok: boolean) => void) | null>(null);

  const finish = useCallback((ok: boolean) => {
    setOpen(false);
    setPassword("");
    setError(null);
    settle.current?.(ok);
    settle.current = null;
  }, []);

  const run = useCallback(async (request: () => Promise<Response>): Promise<Response | null> => {
    const res = await request();
    if (res.status !== 403) return res;
    const body = (await res
      .clone()
      .json()
      .catch(() => null)) as { code?: string } | null;
    if (body?.code !== "reauth_required") return res;
    const confirmed = await new Promise<boolean>((resolve) => {
      settle.current = resolve;
      setOpen(true);
    });
    return confirmed ? request() : null;
  }, []);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch("/api/accounts/reauth/", { method: "POST", body: JSON.stringify({ password }) });
      if (res.ok) finish(true);
      else setError(res.status === 429 ? "Too many attempts. Wait a minute and try again." : "That password is not correct.");
    } catch {
      setError("Can't reach the server.");
    } finally {
      setBusy(false);
    }
  }

  const modal = (
    <Modal
      open={open}
      onClose={() => !busy && finish(false)}
      title="Confirm it's you"
      description="This is a sensitive change. Enter your password to continue."
    >
      <form onSubmit={submit} className="space-y-4">
        <Field label="Password">
          {(id) => (
            <Input
              id={id}
              type="password"
              autoComplete="current-password"
              autoFocus
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          )}
        </Field>
        {error && <ErrorNote>{error}</ErrorNote>}
        <div className="flex justify-end gap-2">
          <Button onClick={() => finish(false)} disabled={busy}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={busy || !password}>
            {busy ? "Checking…" : "Continue"}
          </Button>
        </div>
      </form>
    </Modal>
  );

  return { run, modal };
}
