'use client';

import { useState, useEffect, FormEvent } from 'react';
import { useRouter } from 'next/navigation';
import { Shield, Loader2, Lock, Eye, EyeOff, CheckCircle2, AlertTriangle } from 'lucide-react';

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

type Phase = 'loading' | 'invalid' | 'ready' | 'done';

export default function AcceptInvitePage() {
  const router = useRouter();
  const [token, setToken] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>('loading');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Read token from the URL and validate it.
  useEffect(() => {
    const t = new URLSearchParams(window.location.search).get('token');
    if (!t) { setPhase('invalid'); return; }
    setToken(t);
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/auth/invite/${encodeURIComponent(t)}`);
        if (!res.ok) { setPhase('invalid'); return; }
        const data = await res.json();
        setEmail(data.email ?? '');
        setPhase('ready');
      } catch {
        setPhase('invalid');
      }
    })();
  }, []);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    if (password.length < 8) { setError('Password must be at least 8 characters.'); return; }
    if (password !== confirm) { setError('Passwords do not match.'); return; }
    setSubmitting(true);
    try {
      const res = await fetch(`${API_BASE}/auth/invite/${encodeURIComponent(token!)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password }),
      });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        setError(j?.error?.message ?? 'Unable to set your password. The invite may have expired.');
        return;
      }
      setPhase('done');
      setTimeout(() => router.replace('/login'), 2200);
    } catch {
      setError('Unable to reach the server. Please try again.');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center px-4 py-8 bg-gradient-to-br from-slate-50 via-white to-violet-50">
      <div className="w-full max-w-md">
        {/* Brand */}
        <div className="flex flex-col items-center mb-8">
          <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-violet-500 to-indigo-500 shadow-xl shadow-violet-500/25 mb-4">
            <Shield className="h-7 w-7 text-white" />
          </div>
          <h1 className="text-2xl font-bold text-slate-900 tracking-tight">RadiantShield</h1>
          <p className="text-[13px] text-slate-500 mt-1">Set up your account</p>
        </div>

        <div className="enterprise-card p-8">
          {phase === 'loading' && (
            <div className="flex flex-col items-center py-8">
              <Loader2 className="h-6 w-6 animate-spin text-violet-600 mb-3" />
              <p className="text-[13px] text-slate-500">Validating your invitation…</p>
            </div>
          )}

          {phase === 'invalid' && (
            <div className="flex flex-col items-center text-center py-6">
              <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-rose-50 ring-1 ring-inset ring-rose-200 mb-4">
                <AlertTriangle className="h-6 w-6 text-rose-500" />
              </div>
              <p className="text-sm font-semibold text-slate-800">Invitation invalid or expired</p>
              <p className="text-[12px] text-slate-500 mt-1.5">
                This link is no longer valid. Ask an administrator to send you a new invitation.
              </p>
              <button onClick={() => router.replace('/login')} className="btn-secondary mt-5">
                Go to sign in
              </button>
            </div>
          )}

          {phase === 'done' && (
            <div className="flex flex-col items-center text-center py-6">
              <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-emerald-50 ring-1 ring-inset ring-emerald-200 mb-4">
                <CheckCircle2 className="h-6 w-6 text-emerald-600" />
              </div>
              <p className="text-sm font-semibold text-slate-800">Account activated</p>
              <p className="text-[12px] text-slate-500 mt-1.5">
                Your password is set. Redirecting you to sign in…
              </p>
            </div>
          )}

          {phase === 'ready' && (
            <form onSubmit={handleSubmit}>
              <div className="flex items-center gap-3 mb-6">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-violet-50 ring-1 ring-inset ring-violet-600/20">
                  <Lock className="h-4 w-4 text-violet-600" />
                </div>
                <div className="min-w-0">
                  <h2 className="text-[15px] font-semibold text-slate-900">Create your password</h2>
                  <p className="text-[11px] text-slate-500 truncate">for {email}</p>
                </div>
              </div>

              {error && (
                <div className="mb-5 rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-[13px] text-rose-700 flex items-center gap-2">
                  <AlertTriangle className="h-4 w-4 flex-shrink-0" />
                  <span>{error}</span>
                </div>
              )}

              <div className="space-y-4">
                <div>
                  <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">Password</label>
                  <div className="relative">
                    <input
                      type={showPassword ? 'text' : 'password'}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      autoComplete="new-password"
                      required
                      className="w-full rounded-lg bg-white border border-slate-300 px-4 py-2.5 pr-10 text-[13px] text-slate-900 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-violet-500/30 focus:border-violet-500 transition-all"
                      placeholder="At least 8 characters"
                    />
                    <button type="button" onClick={() => setShowPassword(!showPassword)}
                      className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-700 transition-colors"
                      aria-label={showPassword ? 'Hide password' : 'Show password'}>
                      {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                    </button>
                  </div>
                </div>
                <div>
                  <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5">Confirm password</label>
                  <input
                    type={showPassword ? 'text' : 'password'}
                    value={confirm}
                    onChange={(e) => setConfirm(e.target.value)}
                    autoComplete="new-password"
                    required
                    className="w-full rounded-lg bg-white border border-slate-300 px-4 py-2.5 text-[13px] text-slate-900 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-violet-500/30 focus:border-violet-500 transition-all"
                    placeholder="Re-enter your password"
                  />
                </div>
              </div>

              <button
                type="submit"
                disabled={submitting || !password || !confirm}
                className="mt-6 w-full flex items-center justify-center gap-2 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 hover:from-violet-500 hover:to-indigo-500 text-white text-[13px] font-semibold py-2.5 transition-all duration-200 shadow-lg shadow-violet-500/25 disabled:opacity-40 disabled:shadow-none disabled:cursor-not-allowed"
              >
                {submitting ? <><Loader2 className="h-4 w-4 animate-spin" /> Activating…</> : 'Activate account'}
              </button>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
