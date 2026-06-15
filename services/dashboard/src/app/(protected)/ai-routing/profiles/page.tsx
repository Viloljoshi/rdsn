'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { fetcher, apiFetch } from '@/lib/api-client';
import { ProfileEditor, type ProfilePayload, type TagAction } from '@/components/ProfileEditor';
import { SlidersHorizontal, Copy, Pencil, Trash2, Loader2, CheckCircle2, XCircle, Lock } from 'lucide-react';

interface AnonymisationProfile {
  id: number;
  name: string;
  description: string | null;
  base_profile: string | null;
  tag_actions: Record<string, TagAction>;
  is_preset: boolean;
  created_at: string;
}

interface ProfilesResponse {
  profiles: AnonymisationProfile[];
}

export default function ProfilesPage() {
  const { logout, can } = useAuth();
  const router = useRouter();

  const [cloning, setCloning] = useState<AnonymisationProfile | null>(null);
  const [editing, setEditing] = useState<AnonymisationProfile | null>(null);
  const [viewing, setViewing] = useState<AnonymisationProfile | null>(null);
  const [deleteId, setDeleteId] = useState<number | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const { data, error, isLoading, mutate } = useSWR<ProfilesResponse>(
    '/profiles',
    fetcher,
    {
      refreshInterval: 0,
      revalidateOnFocus: true,
      onError: (err) => {
        if (err?.status === 401) { logout(); router.replace('/login'); }
      },
    },
  );

  const profiles = data?.profiles ?? [];
  const presets = profiles.filter((p) => p.is_preset);
  const custom = profiles.filter((p) => !p.is_preset);

  function flash(msg: string) {
    setSuccessMsg(msg);
    setTimeout(() => setSuccessMsg(null), 3500);
  }

  async function handleClone(cloneSource: AnonymisationProfile, payload: ProfilePayload) {
    const res = await apiFetch(`/profiles/clone/${cloneSource.id}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: payload.name, description: payload.description }),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      throw new Error(j?.error?.message ?? `HTTP ${res.status}`);
    }
    await mutate();
    setCloning(null);
    flash(`Profile cloned from "${cloneSource.name}"`);
  }

  async function handleEdit(payload: ProfilePayload) {
    if (!editing) return;
    const res = await apiFetch(`/profiles/${editing.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const j = await res.json().catch(() => ({}));
      throw new Error(j?.error?.message ?? `HTTP ${res.status}`);
    }
    await mutate();
    setEditing(null);
    flash('Profile updated');
  }

  async function handleDelete() {
    if (!deleteId) return;
    setDeleting(true);
    setActionError(null);
    try {
      const res = await apiFetch(`/profiles/${deleteId}`, { method: 'DELETE' });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        setActionError(j?.error?.message ?? `HTTP ${res.status}`);
        return;
      }
      await mutate();
      setDeleteId(null);
      flash('Profile deleted');
    } finally {
      setDeleting(false);
    }
  }

  function closeAll() {
    setCloning(null);
    setEditing(null);
    setViewing(null);
  }

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24 text-slate-500">
        <Loader2 className="h-6 w-6 animate-spin text-teal-600" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="py-8 text-center text-[13px] text-rose-700">
        Failed to load profiles — {error.message}
      </div>
    );
  }

  return (
    <div>
      {/* Header */}
      <div className="mb-6">
        <h1 className="page-title">Anonymisation Profiles</h1>
        <p className="page-subtitle">
          Preset profiles are read-only. Clone a preset to create a custom profile.
        </p>
      </div>

      {/* Feedback */}
      {successMsg && (
        <div className="mb-4 flex items-center gap-2 rounded-lg bg-emerald-50 border border-emerald-200 px-4 py-2.5 text-[13px] text-emerald-700">
          <CheckCircle2 className="h-4 w-4 flex-shrink-0" />
          {successMsg}
        </div>
      )}
      {actionError && (
        <div className="mb-4 flex items-center gap-2 rounded-lg bg-rose-50 border border-rose-200 px-4 py-2.5 text-[13px] text-rose-700">
          <XCircle className="h-4 w-4 flex-shrink-0" />
          {actionError}
        </div>
      )}

      {/* Clone / edit panel */}
      {(cloning || editing || viewing) && (
        <div className="mb-6 enterprise-card p-6">
          <h2 className="text-[15px] font-semibold text-slate-900 mb-5">
            {cloning && `Clone — ${cloning.name}`}
            {editing && `Edit — ${editing.name}`}
            {viewing && `View — ${viewing.name}`}
          </h2>
          <ProfileEditor
            initial={
              cloning
                ? { name: `${cloning.name} (copy)`, description: cloning.description ?? undefined, tag_actions: cloning.tag_actions }
                : editing
                ? { name: editing.name, description: editing.description ?? undefined, tag_actions: editing.tag_actions, is_preset: editing.is_preset }
                : { name: viewing!.name, description: viewing!.description ?? undefined, tag_actions: viewing!.tag_actions }
            }
            readOnly={!!viewing}
            onSubmit={cloning ? (p) => handleClone(cloning, p) : handleEdit}
            onCancel={closeAll}
            submitLabel={cloning ? 'Clone' : 'Update'}
          />
        </div>
      )}

      {/* Preset profiles */}
      {presets.length > 0 && (
        <section className="mb-6">
          <div className="flex items-center gap-2 mb-3">
            <Lock className="h-3.5 w-3.5 text-slate-500" />
            <h2 className="text-[12px] font-semibold uppercase tracking-[0.12em] text-slate-500">Preset Profiles</h2>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {presets.map((profile) => (
              <ProfileCard
                key={profile.id}
                profile={profile}
                onClone={() => { closeAll(); setCloning(profile); }}
                canClone={can('profiles:create')}
                onView={() => { closeAll(); setViewing(profile); }}
              />
            ))}
          </div>
        </section>
      )}

      {/* Custom profiles */}
      <section>
        <div className="flex items-center gap-2 mb-3">
          <SlidersHorizontal className="h-3.5 w-3.5 text-teal-600" />
          <h2 className="text-[12px] font-semibold uppercase tracking-[0.12em] text-teal-700">Custom Profiles</h2>
        </div>
        {custom.length === 0 ? (
          <div className="enterprise-card flex flex-col items-center py-12 gap-3">
            <SlidersHorizontal className="h-10 w-10 text-slate-300" />
            <p className="text-[14px] font-medium text-slate-600">No custom profiles yet</p>
            <p className="text-[12px] text-slate-500">Clone a preset to create a custom anonymisation profile</p>
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {custom.map((profile) => (
              <ProfileCard
                key={profile.id}
                profile={profile}
                onClone={() => { closeAll(); setCloning(profile); }}
                canClone={can('profiles:create')}
                onEdit={can('profiles:edit') ? () => { closeAll(); setEditing(profile); } : undefined}
                onView={() => { closeAll(); setViewing(profile); }}
                onDelete={can('profiles:delete') ? () => { setDeleteId(profile.id); setActionError(null); } : undefined}
                isDeleting={deleteId === profile.id}
                deleting={deleting}
                onConfirmDelete={handleDelete}
                onCancelDelete={() => setDeleteId(null)}
              />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

interface ProfileCardProps {
  profile: AnonymisationProfile;
  onClone: () => void;
  canClone?: boolean;
  onEdit?: () => void;
  onView: () => void;
  onDelete?: () => void;
  isDeleting?: boolean;
  deleting?: boolean;
  onConfirmDelete?: () => void;
  onCancelDelete?: () => void;
}

function ProfileCard({
  profile, onClone, canClone, onEdit, onView, onDelete,
  isDeleting, deleting, onConfirmDelete, onCancelDelete,
}: ProfileCardProps) {
  const tagCount = Object.keys(profile.tag_actions).length;

  return (
    <div
      className="enterprise-card p-5 flex flex-col gap-3 hover:border-slate-300 transition-colors"
      data-testid={`profile-card-${profile.id}`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-[14px] font-semibold text-slate-900 truncate">{profile.name}</span>
            {profile.is_preset && (
              <span className="flex-shrink-0 flex items-center gap-1 rounded-md bg-amber-100 border border-amber-200 px-2 py-0.5 text-[11px] font-semibold text-amber-700">
                <Lock className="h-2.5 w-2.5" />
                Preset
              </span>
            )}
          </div>
          {profile.description && (
            <p className="text-[12px] text-slate-500 mt-1 line-clamp-2">{profile.description}</p>
          )}
        </div>
      </div>

      <div className="text-[12px] text-slate-500">
        {tagCount > 0 ? `${tagCount} tag override${tagCount === 1 ? '' : 's'}` : 'No tag overrides'}
      </div>

      {isDeleting ? (
        <div className="flex items-center gap-2">
          <span className="text-[12px] text-rose-700">Confirm delete?</span>
          <button
            onClick={onConfirmDelete}
            disabled={deleting}
            className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-100 text-[12px] font-semibold text-rose-700 hover:bg-rose-200 disabled:opacity-50 transition-colors"
          >
            {deleting ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
            Delete
          </button>
          <button
            onClick={onCancelDelete}
            className="px-2.5 py-1 rounded-lg text-[12px] text-slate-500 hover:text-slate-800 transition-colors"
          >
            Cancel
          </button>
        </div>
      ) : (
        <div className="flex items-center gap-1.5 flex-wrap">
          <button
            onClick={onView}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-100 text-[12px] font-medium text-slate-600 hover:bg-slate-200 hover:text-slate-800 transition-colors"
          >
            View
          </button>
          {canClone && (
            <button
              onClick={onClone}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-100 text-[12px] font-medium text-slate-600 hover:bg-slate-200 hover:text-slate-800 transition-colors"
              title="Clone this profile"
            >
              <Copy className="h-3 w-3" />
              Clone
            </button>
          )}
          {onEdit && (
            <button
              onClick={onEdit}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-100 text-[12px] font-medium text-slate-600 hover:bg-slate-200 hover:text-slate-800 transition-colors"
            >
              <Pencil className="h-3 w-3" />
              Edit
            </button>
          )}
          {onDelete && (
            <button
              onClick={onDelete}
              className="ml-auto p-1.5 rounded-lg text-slate-400 hover:text-rose-700 hover:bg-rose-50 transition-colors"
              title="Delete profile"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      )}
    </div>
  );
}
