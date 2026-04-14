'use client';

import { useState, FormEvent } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/auth-context';
import { Shield, Loader2, Eye, EyeOff, Lock, AlertTriangle } from 'lucide-react';

const COMPLIANCE_BADGES = [
  { label: 'HIPAA',     desc: 'Safe Harbor compliant' },
  { label: 'GDPR',      desc: 'Art. 25 pseudonymisation' },
  { label: 'DPDP 2023', desc: 'India data protection' },
  { label: 'IT Act',    desc: 'Encryption compliant' },
];

export default function LoginPage() {
  const { login } = useAuth();
  const router = useRouter();

  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    setLoading(true);

    const body = new URLSearchParams({ username, password, grant_type: 'password' });

    try {
      const res = await fetch(
        `${process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000'}/auth/token`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: body.toString(),
        },
      );

      if (res.status === 401) {
        setError('Invalid credentials. Please check your username and password.');
        return;
      }
      if (!res.ok) {
        setError(`Server error (${res.status}) \u2014 please try again or contact your administrator.`);
        return;
      }

      const data = await res.json();
      login(data.access_token);
      router.replace('/studies');
    } catch {
      setError('Unable to connect to the authentication service. Please verify the server is running.');
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen flex bg-[#060a13]">
      {/* Left panel: branding */}
      <div className="hidden lg:flex lg:w-[480px] flex-col justify-between bg-gradient-to-br from-[#0c1322] to-[#0a0f1a] border-r border-white/[0.06] p-10">
        <div>
          <div className="flex items-center gap-3 mb-12">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-gradient-to-br from-indigo-500 to-violet-600 shadow-lg shadow-indigo-500/25">
              <Shield className="h-6 w-6 text-white" />
            </div>
            <div>
              <span className="text-lg font-bold text-white tracking-tight">RadiantShield</span>
              <span className="block text-[10px] font-semibold uppercase tracking-[0.15em] text-indigo-400/70">
                DICOM Security Platform
              </span>
            </div>
          </div>

          <h2 className="text-2xl font-bold text-white leading-tight mb-4">
            Enterprise-Grade DICOM<br />PHI Anonymisation
          </h2>
          <p className="text-[14px] text-slate-400 leading-relaxed max-w-sm">
            Secure, compliant, and auditable de-identification of Protected Health Information
            from medical imaging studies. Built for healthcare institutions that demand
            zero-compromise data privacy.
          </p>

          {/* Feature list */}
          <div className="mt-10 space-y-4">
            {[
              { label: 'End-to-End Encryption', desc: 'AES-256-GCM for data at rest and in transit' },
              { label: 'Immutable Audit Trail', desc: 'Every operation logged to append-only ledger' },
              { label: 'Automated Pipeline', desc: 'Receive, anonymise, deliver \u2014 fully automated' },
              { label: 'PACS Integration', desc: 'Native DICOM C-STORE SCP/SCU protocol support' },
            ].map(({ label, desc }) => (
              <div key={label} className="flex items-start gap-3">
                <div className="flex h-6 w-6 items-center justify-center rounded-md bg-indigo-500/10 ring-1 ring-inset ring-indigo-500/20 mt-0.5 flex-shrink-0">
                  <svg className="w-3 h-3 text-indigo-400" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={3}>
                    <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                  </svg>
                </div>
                <div>
                  <p className="text-[13px] font-medium text-slate-200">{label}</p>
                  <p className="text-[11px] text-slate-500 mt-0.5">{desc}</p>
                </div>
              </div>
            ))}
          </div>
        </div>

        {/* Compliance footer */}
        <div className="pt-6 border-t border-white/[0.04]">
          <p className="text-[10px] uppercase tracking-[0.1em] text-slate-600 font-semibold mb-3">
            Compliance Certifications
          </p>
          <div className="flex flex-wrap gap-2">
            {COMPLIANCE_BADGES.map(({ label, desc }) => (
              <div key={label} className="rounded-md bg-white/[0.03] ring-1 ring-inset ring-white/[0.06] px-3 py-1.5" title={desc}>
                <span className="text-[10px] font-bold uppercase tracking-wider text-slate-400">{label}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Right panel: login form */}
      <div className="flex-1 flex items-center justify-center px-6">
        {/* Ambient glow */}
        <div className="pointer-events-none fixed inset-0">
          <div className="absolute left-1/2 top-1/3 -translate-x-1/2 -translate-y-1/2 h-[500px] w-[500px] rounded-full bg-indigo-600/[0.04] blur-[120px]" />
        </div>

        <div className="relative w-full max-w-[400px]">
          {/* Mobile brand (hidden on lg) */}
          <div className="flex flex-col items-center mb-10 lg:hidden">
            <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-indigo-500 to-violet-600 shadow-xl shadow-indigo-500/25 mb-5">
              <Shield className="h-7 w-7 text-white" />
            </div>
            <h1 className="text-2xl font-bold text-white tracking-tight">RadiantShield</h1>
            <p className="text-[13px] text-slate-500 mt-1">DICOM PHI Anonymisation Platform</p>
          </div>

          {/* Card */}
          <form
            onSubmit={handleSubmit}
            className="enterprise-card bg-gradient-to-br from-slate-900/80 to-slate-800/40 p-8"
          >
            <div className="flex items-center gap-3 mb-6">
              <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-white/[0.04] ring-1 ring-inset ring-white/[0.06]">
                <Lock className="h-4 w-4 text-slate-400" />
              </div>
              <div>
                <h2 className="text-[15px] font-semibold text-white">Sign In</h2>
                <p className="text-[11px] text-slate-500">Authenticate to access the dashboard</p>
              </div>
            </div>

            {error && (
              <div className="mb-5 rounded-lg bg-rose-500/[0.08] border border-rose-500/20 px-4 py-3 text-[13px] text-rose-300 flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 flex-shrink-0" />
                <span>{error}</span>
              </div>
            )}

            <div className="space-y-4">
              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5" htmlFor="username">
                  Username
                </label>
                <input
                  id="username"
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  autoComplete="username"
                  required
                  className="w-full rounded-lg bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 text-[13px] text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 transition-all"
                  placeholder="Enter your username"
                />
              </div>
              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-[0.1em] text-slate-500 mb-1.5" htmlFor="password">
                  Password
                </label>
                <div className="relative">
                  <input
                    id="password"
                    type={showPassword ? 'text' : 'password'}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete="current-password"
                    required
                    className="w-full rounded-lg bg-white/[0.04] border border-white/[0.08] px-4 py-2.5 pr-10 text-[13px] text-slate-200 placeholder-slate-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/40 focus:border-indigo-500/30 transition-all"
                    placeholder="Enter your password"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword(!showPassword)}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300 transition-colors"
                    aria-label={showPassword ? 'Hide password' : 'Show password'}
                  >
                    {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                  </button>
                </div>
              </div>
            </div>

            <button
              type="submit"
              disabled={loading || !username || !password}
              className="mt-6 w-full flex items-center justify-center gap-2 rounded-lg bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-[13px] font-semibold py-2.5 transition-all duration-200 shadow-lg shadow-indigo-500/20 disabled:opacity-40 disabled:shadow-none disabled:cursor-not-allowed"
            >
              {loading ? (
                <><Loader2 className="h-4 w-4 animate-spin" /> Authenticating...</>
              ) : (
                'Sign In'
              )}
            </button>

            {/* Security notice */}
            <div className="mt-5 pt-4 border-t border-white/[0.04]">
              <div className="flex items-start gap-2 text-[10px] text-slate-600">
                <Shield className="h-3 w-3 flex-shrink-0 mt-0.5 text-slate-600" />
                <p>
                  This is a protected medical system. All access attempts are logged and audited.
                  Unauthorised access is prohibited and may be subject to legal action.
                </p>
              </div>
            </div>
          </form>

          {/* Mobile compliance strip */}
          <div className="flex items-center justify-center gap-3 mt-6 lg:hidden">
            {COMPLIANCE_BADGES.map(({ label }) => (
              <span key={label} className="text-[10px] font-bold uppercase tracking-wider text-slate-600">
                {label}
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
