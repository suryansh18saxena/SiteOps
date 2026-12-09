"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import "@xterm/xterm/css/xterm.css";
import { apiFetch, wsUrl } from "@/lib/api";

// idle      -> checking access
// reauth    -> step-up prompt (password or 2FA code)
// denied    -> not an admin / not signed in
// confirm   -> access OK, waiting for the user to deliberately open the shell
// connecting / open / closed -> WebSocket lifecycle
type Phase = "idle" | "reauth" | "denied" | "confirm" | "connecting" | "open" | "closed";

type ServerFrame =
  | { type: "ready"; session_id: string }
  | { type: "output"; data: string }
  | { type: "exit"; exit_code: number | null }
  | { type: "error"; detail: string };

const inputClass =
  "h-9 w-full rounded-lg border border-line-strong bg-surface-2 px-3 text-sm text-fg placeholder:text-muted outline-none focus:border-accent";
const buttonClass =
  "inline-flex h-9 items-center justify-center rounded-lg bg-critical px-3.5 text-sm font-medium text-white transition hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50";

export default function TerminalPage() {
  const { serverId } = useParams<{ serverId: string }>();

  const [phase, setPhase] = useState<Phase>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [otpToken, setOtpToken] = useState("");
  const [submitting, setSubmitting] = useState(false);
  // Bumped to (re)open a session; the terminal effect below depends on it.
  const [attempt, setAttempt] = useState(0);

  const containerRef = useRef<HTMLDivElement | null>(null);

  const checkAccess = useCallback(async () => {
    setMessage(null);
    try {
      const res = await apiFetch("/api/terminal/preflight/");
      if (res.ok) {
        setPhase("confirm");
        return;
      }
      const body: { code?: string; detail?: string } = await res.json().catch(() => ({}));
      if (res.status === 403 && body.code === "reauth_required") {
        setPhase("reauth");
        return;
      }
      setPhase("denied");
      setMessage(
        res.status === 403 && body.detail !== "Authentication credentials were not provided."
          ? "The emergency terminal is restricted to admins."
          : "You need to sign in first.",
      );
    } catch {
      setPhase("denied");
      setMessage("Can't reach the control plane. Check your connection and try again.");
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- initial access check on mount
    void checkAccess();
  }, [checkAccess]);

  async function onReauth(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setMessage(null);
    try {
      const body = otpToken.trim() ? { otp_token: otpToken.trim() } : { password };
      const res = await apiFetch("/api/accounts/reauth/", {
        method: "POST",
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const data: { detail?: string } = await res.json().catch(() => ({}));
        setMessage(data.detail || "Re-authentication failed. Try again.");
        return;
      }
      setPassword("");
      setOtpToken("");
      await checkAccess();
    } catch {
      setMessage("Can't reach the control plane. Check your connection and try again.");
    } finally {
      setSubmitting(false);
    }
  }

  function openSession() {
    setMessage(null);
    setSessionId(null);
    setPhase("connecting");
    setAttempt((n) => n + 1);
  }

  function endSession() {
    setAttempt(0); // tears down the socket; the server closes the PTY and saves the recording
    setSessionId(null);
    setMessage("Session ended. The recording has been saved.");
    setPhase("confirm");
  }

  // One xterm instance + one WebSocket per attempt. All keystrokes go to the
  // control plane, which relays them to the agent's PTY; nothing runs locally.
  useEffect(() => {
    if (attempt === 0 || !containerRef.current) return;
    const container = containerRef.current;
    let disposed = false;
    let cleanup = () => {};

    (async () => {
      const [{ Terminal }, { FitAddon }] = await Promise.all([
        import("@xterm/xterm"),
        import("@xterm/addon-fit"),
      ]);
      if (disposed) return;

      const term = new Terminal({
        cursorBlink: true,
        convertEol: false,
        fontSize: 14,
        fontFamily: "var(--font-geist-mono), ui-monospace, Menlo, monospace",
        scrollback: 5000,
        theme: { background: "#0a0a0a", foreground: "#ededed" },
      });
      const fit = new FitAddon();
      term.loadAddon(fit);
      term.open(container);
      fit.fit();

      const socket = new WebSocket(
        wsUrl(`/ws/terminal/${serverId}/?cols=${term.cols}&rows=${term.rows}`),
      );
      let opened = false;
      let serverError: string | null = null;

      socket.onmessage = (event) => {
        let frame: ServerFrame;
        try {
          frame = JSON.parse(String(event.data)) as ServerFrame;
        } catch {
          return;
        }
        if (frame.type === "ready") {
          opened = true;
          setSessionId(frame.session_id);
          setPhase("open");
          term.focus();
        } else if (frame.type === "output") {
          term.write(frame.data);
        } else if (frame.type === "exit") {
          serverError = `The shell exited${frame.exit_code == null ? "" : ` (code ${frame.exit_code})`}. The recording has been saved.`;
        } else if (frame.type === "error") {
          serverError = frame.detail;
          term.write(`\r\n\x1b[31m${frame.detail}\x1b[0m\r\n`);
        }
      };
      socket.onclose = () => {
        if (disposed) return;
        term.options.disableStdin = true;
        if (opened) {
          term.write("\r\n\x1b[33m[session closed]\x1b[0m\r\n");
          setMessage(serverError || "Session closed. The recording has been saved.");
          setPhase("closed");
        } else if (serverError) {
          setMessage(serverError);
          setPhase("closed");
        } else {
          // Handshake rejected: almost always an expired step-up window.
          void checkAccess().then(() =>
            setMessage((current) => current ?? "The connection was refused. Try again."),
          );
        }
      };

      const input = term.onData((data) => {
        if (opened && socket.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: "input", data }));
        }
      });

      const observer = new ResizeObserver(() => {
        try {
          fit.fit();
        } catch {
          // container not measurable yet
        }
      });
      observer.observe(container);

      cleanup = () => {
        observer.disconnect();
        input.dispose();
        socket.onclose = null;
        socket.onmessage = null;
        socket.close();
        term.dispose();
      };
    })();

    return () => {
      disposed = true;
      cleanup();
    };
  }, [attempt, serverId, checkAccess]);

  const showTerminal = phase === "connecting" || phase === "open" || phase === "closed";

  return (
    <div className="flex h-[calc(100dvh-10rem)] min-h-[420px] flex-col overflow-hidden rounded-xl border border-line bg-[#0a0a09] lg:h-[calc(100dvh-4rem)]">
      <header className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-critical/40 bg-critical/10 px-4 py-2 text-sm">
        <span className="font-semibold text-critical">Emergency terminal</span>
        <span className="font-mono text-xs text-muted">{serverId}</span>
        <span className="text-xs text-fg-2">
          {phase === "open"
            ? `Live — session ${sessionId} is being recorded`
            : phase === "connecting"
              ? "Connecting…"
              : phase === "closed"
                ? "Disconnected"
                : "Not connected"}
        </span>
        <span className="ml-auto flex gap-3">
          {phase === "open" && (
            <button type="button" className="underline" onClick={endSession}>
              End session
            </button>
          )}
          <Link href={`/servers/${serverId}`} className="text-fg-2 hover:text-fg hover:underline">
            Back to server
          </Link>
        </span>
      </header>

      {!showTerminal && (
        <section className="mx-auto flex w-full max-w-md flex-col gap-4 p-6">
          {phase === "idle" && <p className="text-muted">Checking access…</p>}

          {phase === "denied" && (
            <>
              <p role="alert">{message}</p>
              <Link href="/login" className="underline">
                Go to sign in
              </Link>
            </>
          )}

          {phase === "reauth" && (
            <form onSubmit={onReauth} className="flex flex-col gap-3">
              <h1 className="text-lg font-semibold">Confirm it&apos;s you</h1>
              <p className="text-sm text-fg-2">
                Opening a raw shell needs a fresh sign-in. Enter your password, or a 2FA code if
                your account has one.
              </p>
              <label className="flex flex-col gap-1 text-sm">
                Password
                <input
                  type="password"
                  autoComplete="current-password"
                  className={inputClass}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              <label className="flex flex-col gap-1 text-sm">
                2FA code
                <input
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  className={inputClass}
                  value={otpToken}
                  onChange={(e) => setOtpToken(e.target.value)}
                />
              </label>
              {message && (
                <p role="alert" className="text-sm text-critical">
                  {message}
                </p>
              )}
              <button
                type="submit"
                className={buttonClass}
                disabled={submitting || (!password && !otpToken.trim())}
              >
                {submitting ? "Checking…" : "Confirm"}
              </button>
            </form>
          )}

          {phase === "confirm" && (
            <>
              <h1 className="text-lg font-semibold">Open a raw shell on this server?</h1>
              <p className="text-sm text-fg-2">
                This bypasses the one-click actions and their safety checks. Everything the
                terminal prints is recorded and the session is written to the audit log.
              </p>
              {message && (
                <p role="alert" className="text-sm text-critical">
                  {message}
                </p>
              )}
              <button type="button" className={buttonClass} onClick={openSession}>
                Open terminal
              </button>
            </>
          )}
        </section>
      )}

      {/* Kept mounted across connecting/open/closed so xterm has a stable node. */}
      <div className={showTerminal ? "flex min-h-0 flex-1 flex-col" : "hidden"}>
        <div ref={containerRef} className="min-h-0 flex-1 p-2" />
        {phase === "closed" && (
          <div className="flex flex-wrap items-center gap-3 border-t border-line px-4 py-3 text-sm">
            <span role="status">{message}</span>
            <button type="button" className={buttonClass} onClick={() => void checkAccess()}>
              New session
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
