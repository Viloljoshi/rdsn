'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher, apiFetch } from '@/lib/api-client';
import {
  PERMISSION_GROUPS, ALL_PERMISSIONS, USER_MGMT_PERMISSIONS, permissionLabel,
} from '@/lib/permissions';
import {
  Users, UserPlus, ShieldCheck, Eye, Trash2, Loader2, X, Pencil, Mail, Send,
  CheckCircle2, XCircle, ShieldAlert, Lock, SlidersHorizontal, Copy, Clock,
} from 'lucide-react';

interface User {
  id: number;
  username: string;
  email: string;
  display_name: string | null;
  role: string;
  permissions: string[];
  status: string;
  org_id: string;
  created_by: string | null;
  created_at: string | null;
  invite_expires_at: string | null;
}

interface UsersResponse {
  users: User[];
  count: number;
  admin_count: number;
  pending_count: number;
}

interface InviteResult { email: string; invite_url: string; email_sent: boolean; }

type AccessLevel = 'full' | 'readonly' | 'custom';

function deriveLevel(u: User): AccessLevel {
  if (u.role === 'admin') return 'full';
  return (u.permissions?.length ?? 0) > 0 ? 'custom' : 'readonly';
}

function formatDate(iso: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
}

const LEVEL_BADGE: Record<AccessLevel, { label: string; bg: string; ring: string; text: string; icon: typeof ShieldCheck }> = {
  full:     { label: 'Full Access', bg: 'bg-teal-50',  ring: 'ring-teal-600/20',  text: 'text-teal-700',  icon: ShieldCheck },
  readonly: { label: 'Read Only',   bg: 'bg-slate-100', ring: 'ring-slate-300',   text: 'text-slate-600', icon: Eye },
  custom:   { label: 'Custom',      bg: 'bg-blue-50',  ring: 'ring-blue-600/20',  text: 'text-blue-700',  icon: SlidersHorizontal },
};

export default function AccessControlPage() {
  const { role, username, can, logout } = useAuth();
  const router = useRouter();
  const isAdmin = role === 'admin';
  const canCreate = can('users:create');
  const canEdit = can('users:edit');
  const canDeleteUsers = can('users:delete');
  const canManage = canCreate || canEdit || canDeleteUsers;

  const { data, error, isLoading, mutate } = useSWR<UsersResponse>(
    canManage ? '/users' : null, fetcher,
    { refreshInterval: 0, onError: (err) => { if (err?.status === 401) { logout(); router.replace('/login'); } } },
  );

  const [mode, setMode] = useState<'create' | 'edit' | null>(null);
  const [editingUser, setEditingUser] = useState<User | null>(null);
  const [fEmail, setFEmail] = useState('');
  const [fName, setFName] = useState('');
  const [fLevel, setFLevel] = useState<AccessLevel>('readonly');
  const [fPerms, setFPerms] = useState<Set<string>>(new Set());
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [lastInvite, setLastInvite] = useState<InviteResult | null>(null);
  const [copied, setCopied] = useState(false);
  const [deleteEmail, setDeleteEmail] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [resending, setResending] = useState<string | null>(null);

  function flash(msg: string) { setSuccessMsg(msg); setTimeout(() => setSuccessMsg(null), 4000); }

  function resetForm() {
    setMode(null); setEditingUser(null);
    setFEmail(''); setFName(''); setFLevel('readonly'); setFPerms(new Set());
    setFormError(null);
  }
  function openCreate() { resetForm(); setLastInvite(null); setMode('create'); }
  function openEdit(u: User) {
    setMode('edit'); setEditingUser(u);
    setFEmail(u.email); setFName(u.display_name ?? '');
    setFLevel(deriveLevel(u)); setFPerms(new Set(u.permissions ?? []));
    setFormError(null);
  }
  function togglePerm(scope: string) {
    setFPerms((prev) => { const n = new Set(prev); n.has(scope) ? n.delete(scope) : n.add(scope); return n; });
  }
  async function copyLink(url: string) {
    try { await navigator.clipboard.writeText(url); setCopied(true); setTimeout(() => setCopied(false), 1800); } catch {}
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setFormError(null);
    const roleVal = fLevel === 'full' ? 'admin' : 'readonly';
    const permissions = fLevel === 'custom' ? [...fPerms] : [];

    if (mode === 'create') {
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(fEmail.trim())) { setFormError('Enter a valid email address'); return; }
      if (fLevel === 'custom' && permissions.length === 0) { setFormError('Select at least one capability, or choose Read Only'); return; }
    }

    setSubmitting(true);
    try {
      const isEdit = mode === 'edit';
      const url = isEdit ? `/users/${encodeURIComponent(editingUser!.email)}` : '/users';
      const body = isEdit
        ? { role: roleVal, permissions }
        : { email: fEmail.trim().toLowerCase(), display_name: fName.trim() || null, role: roleVal, permissions };
      const res = await apiFetch(url, {
        method: isEdit ? 'PATCH' : 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        setFormError(j?.error?.message ?? `Failed (HTTP ${res.status})`);
        return;
      }
      const result = await res.json().catch(() => ({}));
      await mutate();
      if (isEdit) {
        flash(`“${editingUser!.email}” updated`);
      } else {
        setLastInvite({ email: result.email, invite_url: result.invite_url, email_sent: !!result.email_sent });
        flash(`Invitation created for ${result.email}`);
      }
      resetForm();
    } finally {
      setSubmitting(false);
    }
  }

  async function handleResend(email: string) {
    setResending(email);
    setFormError(null);
    try {
      const res = await apiFetch(`/users/${encodeURIComponent(email)}/resend`, { method: 'POST' });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) { setFormError(j?.error?.message ?? 'Failed to resend invite'); return; }
      setLastInvite({ email: j.email, invite_url: j.invite_url, email_sent: !!j.email_sent });
      flash(`Invitation resent to ${j.email}`);
    } finally {
      setResending(null);
    }
  }

  async function handleDelete(email: string) {
    setDeleting(true);
    try {
      const res = await apiFetch(`/users/${encodeURIComponent(email)}`, { method: 'DELETE' });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        setFormError(j?.error?.message ?? `Failed to remove user (HTTP ${res.status})`);
        return;
      }
      await mutate();
      setDeleteEmail(null);
      flash(`User “${email}” removed`);
    } finally {
      setDeleting(false);
    }
  }

  if (!canManage) {
    return (
      <div>
        <h1 className="page-title">Access Control</h1>
        <p className="page-subtitle">Manage who can access the platform.</p>
        <div className="enterprise-card mt-8 max-w-md mx-auto px-8 py-10 text-center">
          <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-amber-50 ring-1 ring-inset ring-amber-200 mx-auto mb-4">
            <Lock className="h-6 w-6 text-amber-600" />
          </div>
          <p className="text-sm font-semibold text-slate-800">Insufficient permissions</p>
          <p className="text-[12px] text-slate-500 mt-1.5">
            Only users with user-management permissions can manage platform accounts.
          </p>
        </div>
      </div>
    );
  }

  const users = data?.users ?? [];
  const total = data?.count ?? 0;
  const adminCount = data?.admin_count ?? 0;
  const pendingCount = data?.pending_count ?? 0;

  const STATS = [
    { label: 'Users with Access', value: total, sublabel: 'Total accounts', icon: Users, accent: 'from-teal-500 to-cyan-500', iconBg: 'bg-teal-50 ring-teal-600/15', iconColor: 'text-teal-600', valueColor: 'text-slate-900' },
    { label: 'Administrators', value: adminCount, sublabel: 'Full access', icon: ShieldCheck, accent: 'from-emerald-500 to-teal-500', iconBg: 'bg-emerald-50 ring-emerald-600/15', iconColor: 'text-emerald-600', valueColor: 'text-emerald-700' },
    { label: 'Pending Invites', value: pendingCount, sublabel: 'Awaiting activation', icon: Mail, accent: 'from-amber-500 to-orange-500', iconBg: 'bg-amber-50 ring-amber-600/15', iconColor: 'text-amber-600', valueColor: 'text-amber-700' },
  ];

  return (
    <div>
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 mb-6 lg:mb-7">
        <div>
          <h1 className="page-title">Access Control</h1>
          <p className="page-subtitle max-w-xl">
            Invite people by email and choose exactly what they can do. They’ll receive a
            link to set their own password — no shared passwords.
          </p>
        </div>
        {canCreate && (
          <button onClick={() => (mode === 'create' ? resetForm() : openCreate())} className="btn-primary self-start flex-shrink-0">
            {mode === 'create' ? <X className="h-4 w-4" /> : <UserPlus className="h-4 w-4" />}
            {mode === 'create' ? 'Cancel' : 'Invite User'}
          </button>
        )}
      </div>

      {/* Stat cards */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 sm:gap-4 mb-6">
        {STATS.map((s) => {
          const Icon = s.icon;
          return (
            <div key={s.label} className="enterprise-card relative overflow-hidden p-4 sm:p-5">
              <span className={`absolute inset-x-0 top-0 h-1 bg-gradient-to-r ${s.accent} opacity-70`} />
              <div className={`flex h-10 w-10 items-center justify-center rounded-xl ring-1 ring-inset ${s.iconBg}`}>
                <Icon className={`h-[18px] w-[18px] ${s.iconColor}`} />
              </div>
              <p className={`mt-3 text-3xl font-bold tracking-tight tabular-nums ${s.valueColor}`}>{s.value}</p>
              <p className="text-[12px] font-semibold text-slate-700 mt-1">{s.label}</p>
              <p className="text-[10px] text-slate-400 mt-0.5">{s.sublabel}</p>
            </div>
          );
        })}
      </div>

      {/* Feedback */}
      {successMsg && (
        <div className="mb-4 flex items-center gap-2 rounded-lg bg-emerald-50 border border-emerald-200 px-4 py-2.5 text-[13px] text-emerald-700">
          <CheckCircle2 className="h-4 w-4 flex-shrink-0" /> {successMsg}
        </div>
      )}
      {formError && (
        <div className="mb-4 flex items-center gap-2 rounded-lg bg-rose-50 border border-rose-200 px-4 py-2.5 text-[13px] text-rose-700">
          <XCircle className="h-4 w-4 flex-shrink-0" /> {formError}
        </div>
      )}

      {/* Invite link banner (after create/resend) */}
      {lastInvite && (
        <div className="mb-6 enterprise-card border-teal-200 bg-teal-50/40 p-4">
          <div className="flex items-start gap-3">
            <div className="flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-lg bg-teal-100 ring-1 ring-inset ring-teal-600/20">
              <Send className="h-4 w-4 text-teal-700" />
            </div>
            <div className="min-w-0 flex-1">
              <p className="text-[13px] font-semibold text-slate-800">
                Invitation ready for {lastInvite.email}
              </p>
              <p className="text-[12px] text-slate-500 mt-0.5">
                {lastInvite.email_sent
                  ? 'An invitation email has been sent. You can also copy the link below to share it directly.'
                  : 'The email could not be sent — copy the link below and share it with the user directly.'}
              </p>
              <div className="mt-2 flex items-center gap-2">
                <code className="flex-1 truncate rounded-lg bg-white border border-slate-200 px-3 py-1.5 text-[11px] font-mono text-slate-600">
                  {lastInvite.invite_url}
                </code>
                <button onClick={() => copyLink(lastInvite.invite_url)} className="btn-secondary flex-shrink-0">
                  <Copy className="h-3.5 w-3.5" /> {copied ? 'Copied' : 'Copy'}
                </button>
              </div>
            </div>
            <button onClick={() => setLastInvite(null)} className="text-slate-400 hover:text-slate-600 flex-shrink-0"><X className="h-4 w-4" /></button>
          </div>
        </div>
      )}

      {/* Create / Edit form */}
      {mode && (
        <form onSubmit={handleSubmit} className="enterprise-card p-6 mb-6">
          <h2 className="text-[15px] font-semibold text-slate-900 mb-1">
            {mode === 'edit' ? `Edit access — ${editingUser?.email}` : 'Invite a New User'}
          </h2>
          <p className="text-[12px] text-slate-500 mb-5">
            {mode === 'edit' ? 'Change this user’s access level and capabilities.' : 'They’ll get an email with a link to set their own password.'}
          </p>

          {mode === 'create' && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mb-5">
              <div>
                <label className="field-label">Email address</label>
                <input className="input" type="email" placeholder="dr.smith@hospital.org" value={fEmail}
                  onChange={(e) => setFEmail(e.target.value)} autoComplete="off" />
              </div>
              <div>
                <label className="field-label">Display name <span className="text-slate-400">(optional)</span></label>
                <input className="input" placeholder="Dr. Jane Smith" value={fName}
                  onChange={(e) => setFName(e.target.value)} autoComplete="off" />
              </div>
            </div>
          )}

          {/* Access level */}
          <label className="field-label">Access Level</label>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 mb-4">
            {([
              { key: 'full' as AccessLevel, title: 'Full Access', desc: 'Administrator — every capability', icon: ShieldCheck, adminOnly: true },
              { key: 'readonly' as AccessLevel, title: 'Read Only', desc: 'View everything, change nothing', icon: Eye, adminOnly: false },
              { key: 'custom' as AccessLevel, title: 'Custom', desc: 'Pick specific capabilities', icon: SlidersHorizontal, adminOnly: false },
            ]).map((opt) => {
              const Icon = opt.icon;
              const disabled = opt.adminOnly && !isAdmin;
              const active = fLevel === opt.key;
              return (
                <button type="button" key={opt.key} disabled={disabled} onClick={() => setFLevel(opt.key)}
                  title={disabled ? 'Only an administrator can grant Full Access' : undefined}
                  className={`flex items-start gap-2.5 rounded-xl border p-3 text-left transition-all ${
                    active ? 'border-teal-500 bg-teal-50 ring-1 ring-inset ring-teal-500/30' : 'border-slate-200 bg-white hover:border-slate-300'
                  } ${disabled ? 'opacity-40 cursor-not-allowed' : 'cursor-pointer'}`}>
                  <Icon className={`h-4 w-4 mt-0.5 flex-shrink-0 ${active ? 'text-teal-600' : 'text-slate-400'}`} />
                  <div>
                    <p className={`text-[13px] font-semibold ${active ? 'text-teal-800' : 'text-slate-700'}`}>{opt.title}</p>
                    <p className="text-[11px] text-slate-500 mt-0.5">{opt.desc}</p>
                  </div>
                </button>
              );
            })}
          </div>

          {fLevel === 'custom' && (
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 mb-5">
              <div className="flex items-center justify-between mb-3">
                <span className="text-[12px] font-semibold text-slate-700">Capabilities</span>
                <div className="flex items-center gap-2 text-[11px]">
                  <button type="button" onClick={() => setFPerms(new Set(ALL_PERMISSIONS.filter((p) => isAdmin || !USER_MGMT_PERMISSIONS.includes(p))))} className="text-teal-700 hover:text-teal-800 font-medium">Select all</button>
                  <span className="text-slate-300">·</span>
                  <button type="button" onClick={() => setFPerms(new Set())} className="text-slate-500 hover:text-slate-700 font-medium">Clear</button>
                </div>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6 gap-y-4">
                {PERMISSION_GROUPS.map((group) => (
                  <div key={group.area}>
                    <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-500 mb-1.5">{group.area}</p>
                    <div className="space-y-1.5">
                      {group.items.map((item) => {
                        const lockGrant = USER_MGMT_PERMISSIONS.includes(item.scope) && !isAdmin;
                        return (
                          <label key={item.scope}
                            className={`flex items-center gap-2 text-[12px] ${lockGrant ? 'opacity-40 cursor-not-allowed' : 'cursor-pointer text-slate-700'}`}
                            title={lockGrant ? 'Only an administrator can grant user-management permissions' : undefined}>
                            <input type="checkbox" disabled={lockGrant} checked={fPerms.has(item.scope)}
                              onChange={() => togglePerm(item.scope)}
                              className="h-3.5 w-3.5 rounded border-slate-300 text-teal-600 focus:ring-teal-500/30" />
                            {item.label}
                          </label>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="flex flex-col-reverse sm:flex-row sm:justify-end gap-2 sm:gap-3">
            <button type="button" onClick={resetForm} className="btn-secondary w-full sm:w-auto justify-center">Cancel</button>
            <button type="submit" disabled={submitting} className="btn-primary w-full sm:w-auto">
              {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : (mode === 'edit' ? <Pencil className="h-4 w-4" /> : <Send className="h-4 w-4" />)}
              {mode === 'edit' ? 'Save Changes' : 'Send Invitation'}
            </button>
          </div>
        </form>
      )}

      {/* Users table */}
      <div className="table-wrap">
        {isLoading ? (
          <div className="flex items-center justify-center py-16"><Loader2 className="h-5 w-5 animate-spin text-teal-600" /></div>
        ) : error ? (
          <div className="px-6 py-8 text-center text-[13px] text-rose-600 flex flex-col items-center gap-2">
            <ShieldAlert className="h-6 w-6 text-rose-500" /> Failed to load users — {error.message}
          </div>
        ) : users.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 gap-3">
            <Users className="h-10 w-10 text-slate-300" />
            <p className="text-[14px] font-medium text-slate-700">No users yet</p>
          </div>
        ) : (
          <table className="w-full enterprise-table">
            <thead>
              <tr>
                <th>User</th>
                <th>Access</th>
                <th>Status</th>
                <th>Invited</th>
                <th style={{ width: '150px' }} className="text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => {
                const level = deriveLevel(u);
                const meta = LEVEL_BADGE[level];
                const BadgeIcon = meta.icon;
                const isSelf = u.username === username || u.email === username;
                const isProtected = u.username === 'admin';
                const isPending = u.status === 'pending';
                const permList = (u.permissions ?? []).map(permissionLabel).join(', ');
                return (
                  <tr key={u.id}>
                    <td>
                      <div className="flex flex-col">
                        <span className="text-[13px] font-medium text-slate-900">
                          {u.display_name || u.email}
                          {isSelf && <span className="ml-2 text-[10px] font-semibold text-teal-600">(you)</span>}
                        </span>
                        {u.display_name && <span className="text-[11px] text-slate-400 font-mono">{u.email}</span>}
                      </div>
                    </td>
                    <td>
                      <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 ring-inset ${meta.bg} ${meta.ring} ${meta.text}`}
                        title={level === 'custom' ? permList : undefined}>
                        <BadgeIcon className="h-3 w-3" />
                        {meta.label}{level === 'custom' ? ` · ${u.permissions.length}` : ''}
                      </span>
                    </td>
                    <td>
                      {isPending ? (
                        <span className="inline-flex items-center gap-1.5 text-[12px] text-amber-700">
                          <Clock className="h-3 w-3" /> Invited
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1.5 text-[12px] text-emerald-600">
                          <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" /> Active
                        </span>
                      )}
                    </td>
                    <td className="text-[12px] text-slate-500 font-mono">{formatDate(u.created_at)}</td>
                    <td className="text-right">
                      {deleteEmail === u.email ? (
                        <div className="inline-flex items-center gap-2">
                          <button onClick={() => handleDelete(u.email)} disabled={deleting}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-100 text-[12px] font-semibold text-rose-700 hover:bg-rose-200 disabled:opacity-50 transition-colors">
                            {deleting ? <Loader2 className="h-3 w-3 animate-spin" /> : null} Confirm
                          </button>
                          <button onClick={() => setDeleteEmail(null)} className="px-2.5 py-1 rounded-lg text-[12px] text-slate-500 hover:text-slate-800 transition-colors">Cancel</button>
                        </div>
                      ) : (
                        <div className="inline-flex items-center gap-1 justify-end">
                          {canCreate && isPending && (
                            <button onClick={() => handleResend(u.email)} disabled={resending === u.email}
                              title="Resend invitation"
                              className="inline-flex items-center justify-center h-8 w-8 rounded-lg text-slate-400 hover:text-amber-700 hover:bg-amber-50 disabled:opacity-50 transition-colors">
                              {resending === u.email ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
                            </button>
                          )}
                          {canEdit && (
                            <button onClick={() => openEdit(u)} title="Edit access"
                              className="inline-flex items-center justify-center h-8 w-8 rounded-lg text-slate-400 hover:text-teal-700 hover:bg-teal-50 transition-colors">
                              <Pencil className="h-3.5 w-3.5" />
                            </button>
                          )}
                          {canDeleteUsers && (
                            <button onClick={() => { setDeleteEmail(u.email); setFormError(null); }}
                              disabled={isSelf || isProtected}
                              title={isProtected ? 'The built-in admin cannot be removed' : isSelf ? 'You cannot remove your own account' : 'Remove user'}
                              className="inline-flex items-center justify-center h-8 w-8 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50 disabled:opacity-30 disabled:hover:bg-transparent disabled:hover:text-slate-400 disabled:cursor-not-allowed transition-colors">
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
