"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import useSWR from "swr";
import { Pencil, Plus, ShieldCheck, Trash2, Users } from "lucide-react";
import { useStepUp } from "@/components/StepUp";
import { Button, Card, EmptyState, ErrorNote, Field, IconButton, Input, Modal, PageHeader, Select, Skeleton, StatusPill } from "@/components/ui";
import { apiFetch } from "@/lib/api";
import { timeAgo } from "@/lib/format";
import { describeError, fetchJson, useMe } from "@/lib/hooks";
import type { Role, UserAccount } from "@/lib/types";

type Editing = { mode: "create" } | { mode: "edit"; user: UserAccount } | { mode: "delete"; user: UserAccount };

const EMPTY_FORM = { username: "", email: "", role: "viewer" as Role, password: "", is_active: true, reset_two_factor: false };

export default function UsersPage() {
  const { data: me } = useMe();
  const isAdmin = me?.role === "admin";
  const { data: users, error, mutate } = useSWR<UserAccount[]>(isAdmin ? "/api/accounts/users/" : null, fetchJson);
  const { run, modal } = useStepUp();
  const [editing, setEditing] = useState<Editing | null>(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  if (me && !isAdmin)
    return (
      <Card>
        <EmptyState
          icon={<Users className="h-8 w-8" />}
          title="Admins only"
          description="Only admin users can manage accounts."
          action={
            <Link href="/dashboard">
              <Button>Back to dashboard</Button>
            </Link>
          }
        />
      </Card>
    );

  function open(next: Editing) {
    setFormError(null);
    setForm(
      next.mode === "edit"
        ? { ...EMPTY_FORM, username: next.user.username, email: next.user.email, role: next.user.role, is_active: next.user.is_active }
        : EMPTY_FORM,
    );
    setEditing(next);
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!editing) return;
    setBusy(true);
    setFormError(null);
    try {
      const request = () => {
        if (editing.mode === "create")
          return apiFetch("/api/accounts/users/", {
            method: "POST",
            body: JSON.stringify({ username: form.username.trim(), email: form.email.trim(), role: form.role, password: form.password }),
          });
        if (editing.mode === "delete") return apiFetch(`/api/accounts/users/${editing.user.id}/`, { method: "DELETE" });
        const body: Record<string, unknown> = { email: form.email.trim(), role: form.role, is_active: form.is_active };
        if (form.password) body.password = form.password;
        if (form.reset_two_factor) body.reset_two_factor = true;
        return apiFetch(`/api/accounts/users/${editing.user.id}/`, { method: "PATCH", body: JSON.stringify(body) });
      };
      const res = await run(request);
      if (!res) return; // re-auth cancelled
      if (!res.ok) {
        setFormError(await describeError(res));
        return;
      }
      setEditing(null);
      await mutate();
    } catch {
      setFormError("Can't reach the server.");
    } finally {
      setBusy(false);
    }
  }

  const isSelf = editing?.mode === "edit" && editing.user.id === me?.id;

  return (
    <>
      {modal}
      <PageHeader
        title="Users"
        description="Admins can change things and open terminals. Viewers can only look."
        actions={
          <Button variant="primary" onClick={() => open({ mode: "create" })}>
            <Plus className="h-4 w-4" /> Add user
          </Button>
        }
      />

      {error && !users && <ErrorNote>Couldn&apos;t load users.</ErrorNote>}
      {!users && !error && <Skeleton className="h-48 w-full rounded-xl" />}

      {users && (
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-sm">
              <thead className="border-b border-line bg-surface-2/50">
                <tr className="text-left text-xs text-muted">
                  <th className="px-4 py-2.5 font-medium">User</th>
                  <th className="px-4 py-2.5 font-medium">Role</th>
                  <th className="px-4 py-2.5 font-medium">Two-factor</th>
                  <th className="px-4 py-2.5 font-medium">Last sign-in</th>
                  <th className="px-4 py-2.5 font-medium">Status</th>
                  <th className="px-4 py-2.5" />
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {users.map((u) => (
                  <tr key={u.id} className="hover:bg-surface-2">
                    <td className="px-4 py-2.5">
                      <div className="flex items-center gap-2.5">
                        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-surface-3 text-xs font-semibold uppercase text-fg">
                          {u.username.slice(0, 1)}
                        </span>
                        <div className="min-w-0">
                          <p className="truncate font-medium text-fg">
                            {u.username}
                            {u.id === me?.id && <span className="ml-1.5 text-xs font-normal text-muted">(you)</span>}
                          </p>
                          {u.email && <p className="truncate text-xs text-muted">{u.email}</p>}
                        </div>
                      </div>
                    </td>
                    <td className="px-4 py-2.5 capitalize text-fg-2">{u.role}</td>
                    <td className="px-4 py-2.5">
                      {u.two_factor_enabled ? (
                        <span className="inline-flex items-center gap-1 text-fg-2">
                          <ShieldCheck className="h-4 w-4 text-good" aria-hidden /> On
                        </span>
                      ) : (
                        <span className={u.role === "admin" ? "text-warning" : "text-muted"}>Off</span>
                      )}
                    </td>
                    <td className="px-4 py-2.5 text-fg-2">{timeAgo(u.last_login)}</td>
                    <td className="px-4 py-2.5">
                      <StatusPill status={u.is_active ? "active" : "inactive"} label={u.is_active ? "Active" : "Deactivated"} />
                    </td>
                    <td className="px-2 py-2.5">
                      <div className="flex justify-end">
                        <IconButton label={`Edit ${u.username}`} onClick={() => open({ mode: "edit", user: u })}>
                          <Pencil className="h-4 w-4" />
                        </IconButton>
                        <IconButton label={`Delete ${u.username}`} disabled={u.id === me?.id} onClick={() => open({ mode: "delete", user: u })}>
                          <Trash2 className="h-4 w-4" />
                        </IconButton>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      <Modal
        open={editing !== null}
        onClose={() => !busy && setEditing(null)}
        title={editing?.mode === "create" ? "Add user" : editing?.mode === "delete" ? `Delete ${editing.user.username}?` : `Edit ${editing?.user.username ?? ""}`}
        description={
          editing?.mode === "delete"
            ? "They are signed out and can no longer sign in. Their past actions stay in the audit log."
            : undefined
        }
      >
        <form onSubmit={submit} className="space-y-4">
          {editing?.mode === "create" && (
            <Field label="Username">
              {(id) => (
                <Input id={id} required autoCapitalize="none" autoCorrect="off" autoComplete="off" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} />
              )}
            </Field>
          )}
          {editing?.mode !== "delete" && (
            <>
              <Field label="Email (optional)">
                {(id) => <Input id={id} type="email" autoComplete="off" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />}
              </Field>
              <Field label="Role" hint={isSelf ? "You can't change your own role." : "Admins can restart, deploy, open terminals and manage users."}>
                {(id) => (
                  <Select id={id} value={form.role} disabled={isSelf} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>
                    <option value="viewer">Viewer (read-only)</option>
                    <option value="admin">Admin</option>
                  </Select>
                )}
              </Field>
              <Field
                label={editing?.mode === "create" ? "Password" : "New password (optional)"}
                hint={editing?.mode === "create" ? "At least 8 characters. Share it with them securely; they can change it in Settings." : "Leave empty to keep the current password."}
              >
                {(id) => (
                  <Input
                    id={id}
                    type="password"
                    autoComplete="new-password"
                    required={editing?.mode === "create"}
                    minLength={8}
                    value={form.password}
                    onChange={(e) => setForm({ ...form, password: e.target.value })}
                  />
                )}
              </Field>
            </>
          )}
          {editing?.mode === "edit" && (
            <div className="space-y-2 text-sm text-fg-2">
              <label className="flex items-center gap-2">
                <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={form.is_active} disabled={isSelf} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} />
                Account is active (can sign in)
              </label>
              {editing.user.two_factor_enabled && (
                <label className="flex items-center gap-2">
                  <input type="checkbox" className="h-4 w-4 accent-[var(--accent)]" checked={form.reset_two_factor} onChange={(e) => setForm({ ...form, reset_two_factor: e.target.checked })} />
                  Reset two-factor (they lost their phone)
                </label>
              )}
            </div>
          )}
          {formError && <ErrorNote>{formError}</ErrorNote>}
          <div className="flex justify-end gap-2">
            <Button onClick={() => setEditing(null)} disabled={busy}>
              Cancel
            </Button>
            <Button type="submit" variant={editing?.mode === "delete" ? "danger" : "primary"} disabled={busy}>
              {busy ? "Working…" : editing?.mode === "create" ? "Create user" : editing?.mode === "delete" ? "Delete user" : "Save changes"}
            </Button>
          </div>
        </form>
      </Modal>
    </>
  );
}
