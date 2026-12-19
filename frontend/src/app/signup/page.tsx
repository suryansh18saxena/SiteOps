"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import useSWR from "swr";
import { Activity } from "lucide-react";
import { Button, ErrorNote, Field, Input } from "@/components/ui";
import { apiFetch } from "@/lib/api";
import { fetchJson } from "@/lib/hooks";

type FieldName = "workspace_name" | "username" | "email" | "password";
type FieldErrors = Partial<Record<FieldName, string>>;

const FIELDS: FieldName[] = ["workspace_name", "username", "email", "password"];

/** Obvious mistakes caught before sending: every attempt counts toward the sign-up limit. */
function validate(v: Record<FieldName, string>): FieldErrors {
  const errors: FieldErrors = {};
  if (!v.workspace_name.trim()) errors.workspace_name = "Give your workspace a name.";
  if (!v.username) errors.username = "Choose a username.";
  else if (!/^[\w.@+-]+$/.test(v.username)) errors.username = "Use only letters, numbers and @ . + - _";
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v.email)) errors.email = "Enter a valid email address.";
  if (v.password.length < 8) errors.password = "Use at least 8 characters.";
  else if (/^\d+$/.test(v.password)) errors.password = "Use letters as well as numbers.";
  else if (v.username && v.password.toLowerCase().includes(v.username.toLowerCase()))
    errors.password = "Don't use your username in your password.";
  return errors;
}

function FieldError({ message }: { message?: string }) {
  if (!message) return null;
  return (
    <p className="text-xs text-critical" role="alert">
      {message}
    </p>
  );
}

export default function SignupPage() {
  const router = useRouter();
  const { data: status } = useSWR<{ open: boolean }>("/api/accounts/signup/", fetchJson, {
    revalidateOnFocus: false,
  });
  const [values, setValues] = useState<Record<FieldName, string>>({
    workspace_name: "",
    username: "",
    email: "",
    password: "",
  });
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const set = (name: FieldName) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setValues((v) => ({ ...v, [name]: e.target.value }));

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const problems = validate(values);
    setFieldErrors(problems);
    if (Object.keys(problems).length) return;
    setSubmitting(true);
    try {
      const res = await apiFetch("/api/accounts/signup/", {
        method: "POST",
        body: JSON.stringify({ ...values, workspace_name: values.workspace_name.trim() }),
      });
      if (res.status === 201) {
        router.replace("/dashboard");
        return;
      }
      const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
      if (res.status === 429) {
        setError("Too many sign-ups from this network. Try again in an hour.");
        return;
      }
      const errors: FieldErrors = {};
      for (const name of FIELDS) {
        const value = body[name];
        if (Array.isArray(value) && typeof value[0] === "string") errors[name] = value.join(" ");
      }
      setFieldErrors(errors);
      if (!Object.keys(errors).length) {
        setError(typeof body.detail === "string" ? body.detail : "Couldn't create the workspace. Try again.");
      }
    } catch {
      setError("Can't reach SiteOps. Check your connection and try again.");
    } finally {
      setSubmitting(false);
    }
  }

  const closed = status?.open === false;

  return (
    <main className="relative flex min-h-dvh items-center justify-center overflow-hidden p-6">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 bg-[radial-gradient(60rem_30rem_at_50%_-10%,rgba(57,135,229,0.18),transparent)]"
      />
      <div className="relative w-full max-w-sm">
        <div className="mb-8 flex flex-col items-center gap-3 text-center">
          <Link
            href="/"
            aria-label="SiteOps home"
            className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent text-white shadow-lg shadow-accent/20"
          >
            <Activity className="h-5 w-5" aria-hidden />
          </Link>
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-fg">Create your workspace</h1>
            <p className="mt-1 text-sm text-muted">You&apos;ll be its admin. Invite your team once you&apos;re in.</p>
          </div>
        </div>

        {closed ? (
          <div className="space-y-4 rounded-2xl border border-line bg-surface p-6 text-sm shadow-2xl">
            <p className="text-fg">Sign-up is closed on this SiteOps.</p>
            <p className="text-muted">Ask an admin of an existing workspace to add you as a user.</p>
            <Link href="/login" className="inline-block text-accent hover:underline">
              Sign in instead
            </Link>
          </div>
        ) : (
          <form onSubmit={onSubmit} className="space-y-4 rounded-2xl border border-line bg-surface p-6 shadow-2xl" noValidate>
            <Field label="Workspace name" hint="Your company or team, e.g. Acme Hosting.">
              {(id) => (
                <>
                  <Input
                    id={id}
                    required
                    maxLength={100}
                    autoComplete="organization"
                    value={values.workspace_name}
                    onChange={set("workspace_name")}
                    aria-invalid={Boolean(fieldErrors.workspace_name)}
                    className="h-10"
                  />
                  <FieldError message={fieldErrors.workspace_name} />
                </>
              )}
            </Field>
            <Field label="Username">
              {(id) => (
                <>
                  <Input
                    id={id}
                    required
                    autoComplete="username"
                    autoCapitalize="none"
                    autoCorrect="off"
                    value={values.username}
                    onChange={set("username")}
                    aria-invalid={Boolean(fieldErrors.username)}
                    className="h-10"
                  />
                  <FieldError message={fieldErrors.username} />
                </>
              )}
            </Field>
            <Field label="Email">
              {(id) => (
                <>
                  <Input
                    id={id}
                    type="email"
                    required
                    autoComplete="email"
                    value={values.email}
                    onChange={set("email")}
                    aria-invalid={Boolean(fieldErrors.email)}
                    className="h-10"
                  />
                  <FieldError message={fieldErrors.email} />
                </>
              )}
            </Field>
            <Field label="Password" hint="At least 8 characters, not a common password.">
              {(id) => (
                <>
                  <Input
                    id={id}
                    type="password"
                    required
                    autoComplete="new-password"
                    value={values.password}
                    onChange={set("password")}
                    aria-invalid={Boolean(fieldErrors.password)}
                    className="h-10"
                  />
                  <FieldError message={fieldErrors.password} />
                </>
              )}
            </Field>

            {error && (
              <div role="alert">
                <ErrorNote>{error}</ErrorNote>
              </div>
            )}

            <Button type="submit" variant="primary" disabled={submitting} className="h-10 w-full">
              {submitting ? "Creating workspace…" : "Create workspace"}
            </Button>
          </form>
        )}

        <p className="mt-6 text-center text-sm text-muted">
          Already have an account?{" "}
          <Link href="/login" className="text-accent hover:underline">
            Sign in
          </Link>
        </p>
      </div>
    </main>
  );
}
