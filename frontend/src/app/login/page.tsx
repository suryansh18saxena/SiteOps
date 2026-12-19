"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Activity } from "lucide-react";
import { Button, ErrorNote, Field, Input } from "@/components/ui";
import { apiFetch } from "@/lib/api";

type LoginResponse = {
  otp_required?: boolean;
  detail?: string;
  username?: string;
};

export default function LoginPage() {
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [otpToken, setOtpToken] = useState("");
  const [otpRequired, setOtpRequired] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const body: Record<string, string> = { username, password };
      if (otpRequired) body.otp_token = otpToken.trim();

      const res = await apiFetch("/api/accounts/login/", {
        method: "POST",
        body: JSON.stringify(body),
      });
      const data: LoginResponse = await res.json().catch(() => ({}));

      if (res.ok && data.otp_required) {
        // Password accepted; the account has 2FA, so ask for the code.
        setOtpRequired(true);
        return;
      }
      if (res.ok) {
        const next = new URLSearchParams(window.location.search).get("next");
        router.replace(next && next.startsWith("/") && !next.startsWith("//") ? next : "/dashboard");
        return;
      }

      if (data.otp_required) {
        setOtpRequired(true);
        setOtpToken("");
      }
      if (res.status === 403 || res.status === 429) {
        setError(data.detail || "Too many failed attempts. Try again later.");
      } else {
        setError(data.detail || "Sign-in failed. Check your details and try again.");
      }
    } catch {
      setError("Can't reach the server. Check your connection and try again.");
    } finally {
      setSubmitting(false);
    }
  }

  function resetOtpStep() {
    setOtpRequired(false);
    setOtpToken("");
    setError(null);
  }

  return (
    <main className="relative flex min-h-dvh items-center justify-center overflow-hidden p-6">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 bg-[radial-gradient(60rem_30rem_at_50%_-10%,rgba(57,135,229,0.18),transparent)]"
      />
      <div className="relative w-full max-w-sm">
        <div className="mb-8 flex flex-col items-center gap-3 text-center">
          <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent text-white shadow-lg shadow-accent/20">
            <Activity className="h-5 w-5" aria-hidden />
          </span>
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-fg">Sign in to SiteOps</h1>
            <p className="mt-1 text-sm text-muted">Your servers, from anywhere.</p>
          </div>
        </div>

        <form onSubmit={onSubmit} className="space-y-4 rounded-2xl border border-line bg-surface p-6 shadow-2xl">
          {!otpRequired ? (
            <>
              <Field label="Username">
                {(id) => (
                  <Input
                    id={id}
                    autoComplete="username"
                    autoCapitalize="none"
                    autoCorrect="off"
                    required
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    className="h-10"
                  />
                )}
              </Field>
              <Field label="Password">
                {(id) => (
                  <Input
                    id={id}
                    type="password"
                    autoComplete="current-password"
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="h-10"
                  />
                )}
              </Field>
            </>
          ) : (
            <Field label="Authentication code" hint="Enter the 6-digit code from your authenticator app.">
              {(id) => (
                <Input
                  id={id}
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  pattern="[0-9]*"
                  maxLength={8}
                  autoFocus
                  required
                  value={otpToken}
                  onChange={(e) => setOtpToken(e.target.value)}
                  className="h-11 text-center text-lg tracking-[0.4em]"
                />
              )}
            </Field>
          )}

          {error && (
            <div role="alert">
              <ErrorNote>{error}</ErrorNote>
            </div>
          )}

          <Button type="submit" variant="primary" disabled={submitting} className="h-10 w-full">
            {submitting ? "Signing in…" : otpRequired ? "Verify" : "Sign in"}
          </Button>

          {otpRequired && (
            <button type="button" onClick={resetOtpStep} className="w-full text-center text-sm text-muted hover:text-fg">
              Use a different account
            </button>
          )}
        </form>
        <p className="mt-6 text-center text-sm text-muted">
          New to SiteOps?{" "}
          <Link href="/signup" className="text-accent hover:underline">
            Create a workspace
          </Link>
        </p>
      </div>
    </main>
  );
}
