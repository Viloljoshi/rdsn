'use client';

import { useState } from 'react';
import useSWR from 'swr';
import { apiFetch, fetcher } from '@/lib/api-client';
import { Download, Server, ShieldCheck, Loader2, CheckCircle2, AlertTriangle, Cpu, Package } from 'lucide-react';

const AI_TRANSPORTS = [
  { value: 'none', label: 'None — don\'t forward' },
  { value: 'cstore', label: 'DICOM C-STORE' },
  { value: 'stow', label: 'DICOMweb STOW-RS' },
];

interface ProfileRow {
  id: number;
  name: string;
  base_profile: string | null;
  tag_actions: Record<string, string>;
}

const OS_OPTIONS = [
  { value: 'linux', label: 'Linux (x64)' },
  { value: 'mac', label: 'macOS' },
  { value: 'windows', label: 'Windows (x64)' },
];

/**
 * The edge-CLI download form — the primary action of the Configuration page.
 * Builds a pre-configured, downloadable CLI package for a hospital edge.
 */
export function EdgePackageForm() {
  const { data: profilesData } = useSWR<{ profiles: ProfileRow[] }>('/profiles', fetcher);
  const profiles = profilesData?.profiles ?? [];

  const [siteName, setSiteName] = useState('');
  const [gatewayUrl, setGatewayUrl] = useState(
    typeof window !== 'undefined' ? window.location.origin.replace(/:\d+$/, ':8000') : '',
  );
  const [pacsAe, setPacsAe] = useState('');
  const [pacsHost, setPacsHost] = useState('');
  const [pacsPort, setPacsPort] = useState('11112');
  const [edgeAe, setEdgeAe] = useState('RS_EDGE');
  const [os, setOs] = useState('linux');
  // Single profile is baked at a time — it is both the included AND the default profile.
  const [selectedProfile, setSelectedProfile] = useState<string>('');
  const [aiTransport, setAiTransport] = useState('cstore');
  const [aiAe, setAiAe] = useState('AI_VENDOR');
  const [aiHost, setAiHost] = useState('ai-vendor-simulator');
  const [aiPort, setAiPort] = useState('11115');
  const [aiUrl, setAiUrl] = useState('');
  const [reviewRequired, setReviewRequired] = useState(false);
  const [ledgerPassphraseRequired, setLedgerPassphraseRequired] = useState(true);
  const [status, setStatus] = useState<'idle' | 'building' | 'done' | 'error'>('idle');
  const [error, setError] = useState<string | null>(null);

  async function generate() {
    setStatus('building');
    setError(null);
    try {
      const chosen = profiles.find((p) => p.name === selectedProfile);
      const body = {
        site_name: siteName,
        gateway_url: gatewayUrl,
        edge_ae: edgeAe,
        os,
        pacs: pacsAe && pacsHost ? { ae_title: pacsAe, host: pacsHost, port: Number(pacsPort) } : undefined,
        profiles: chosen
          ? { [chosen.name]: { base_profile: chosen.base_profile ?? 'strict', tag_actions: chosen.tag_actions ?? {} } }
          : {},
        default_profile: selectedProfile || undefined,
        review_required: reviewRequired,
        ledger_passphrase_required: ledgerPassphraseRequired,
        ai:
          aiTransport === 'none'
            ? { transport: 'none' }
            : aiTransport === 'stow'
              ? { transport: 'stow', url: aiUrl }
              : { transport: 'cstore', ae_title: aiAe, host: aiHost, port: Number(aiPort) },
      };
      const res = await apiFetch('/cli/package', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw new Error(`Package build failed (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `radiantshield-edge-${siteName || 'site'}.zip`;
      a.click();
      URL.revokeObjectURL(url);
      setStatus('done');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unknown error');
      setStatus('error');
    }
  }

  const canBuild = Boolean(siteName.trim() && gatewayUrl.trim() && selectedProfile);

  return (
    <section className="mb-10">
      <div className="flex items-center gap-3 mb-4">
        <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-500/10 ring-1 ring-inset ring-indigo-500/20">
          <Package className="h-4 w-4 text-indigo-400" />
        </div>
        <div>
          <h2 className="text-[15px] font-semibold text-white">Edge CLI Package</h2>
          <p className="text-[12px] text-slate-500">
            Configure a hospital edge and download its pre-built CLI. Anonymisation + the PHI vault
            run on the edge; the encryption key is generated there and never leaves it.
          </p>
        </div>
      </div>

      <div className="enterprise-card p-6 space-y-6">
        {/* Site */}
        <div>
          <label className="block text-[12px] font-medium text-slate-400 mb-1">Site name</label>
          <input value={siteName} onChange={(e) => setSiteName(e.target.value)}
            placeholder="general-hospital"
            className="w-full rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
        </div>

        <div>
          <label className="block text-[12px] font-medium text-slate-400 mb-1">Platform gateway URL (the edge will reach this)</label>
          <input value={gatewayUrl} onChange={(e) => setGatewayUrl(e.target.value)}
            placeholder="https://radiantshield.example.com:8000"
            className="w-full rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
        </div>

        {/* PACS */}
        <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
          <Server className="h-3.5 w-3.5" /> Hospital PACS (for return-to-PACS)
        </div>
        <div className="grid grid-cols-3 gap-3">
          <input value={pacsAe} onChange={(e) => setPacsAe(e.target.value)} placeholder="AE title (HOROS)"
            className="rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
          <input value={pacsHost} onChange={(e) => setPacsHost(e.target.value)} placeholder="host / IP"
            className="rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
          <input value={pacsPort} onChange={(e) => setPacsPort(e.target.value)} placeholder="port"
            className="rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
        </div>

        {/* Edge AE + OS */}
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-[12px] font-medium text-slate-400 mb-1">Edge AE title (auto)</label>
            <input value={edgeAe} onChange={(e) => setEdgeAe(e.target.value)} maxLength={16}
              className="w-full rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
          </div>
          <div>
            <label className="block text-[12px] font-medium text-slate-400 mb-1">Target OS</label>
            <select value={os} onChange={(e) => setOs(e.target.value)}
              className="w-full rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200">
              {OS_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </div>
        </div>

        {/* Profiles — single select (the chosen profile is also the default) */}
        <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
          <ShieldCheck className="h-3.5 w-3.5" /> Anonymisation profile to bake
        </div>
        <div className="space-y-2">
          {profiles.map((p) => (
            <label key={p.id} className="flex items-center gap-3 rounded-lg bg-white/[0.02] px-3 py-2 ring-1 ring-inset ring-white/[0.05] cursor-pointer">
              <input type="radio" name="profile" checked={selectedProfile === p.name}
                onChange={() => setSelectedProfile(p.name)} />
              <span className="text-[13px] text-slate-200">{p.name}</span>
              <span className="text-[11px] text-slate-500">base: {p.base_profile ?? 'strict'}</span>
            </label>
          ))}
          {profiles.length === 0 && <p className="text-[12px] text-slate-600">No profiles configured yet.</p>}
        </div>

        {/* AI destination (optional) */}
        <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
          <Cpu className="h-3.5 w-3.5" /> AI destination <span className="text-slate-600 normal-case font-normal">(optional)</span>
        </div>
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-[12px] font-medium text-slate-400 mb-1">Forward transport</label>
              <select value={aiTransport} onChange={(e) => setAiTransport(e.target.value)}
                className="w-full rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200">
                {AI_TRANSPORTS.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
              </select>
            </div>
            <label className="flex items-end gap-2 pb-2 text-[12px] text-slate-300">
              <input type="checkbox" checked={reviewRequired} onChange={(e) => setReviewRequired(e.target.checked)} />
              Require review before forwarding
            </label>
          </div>
          {aiTransport === 'cstore' && (
            <div className="grid grid-cols-3 gap-3">
              <input value={aiAe} onChange={(e) => setAiAe(e.target.value)} placeholder="AI AE title"
                className="rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
              <input value={aiHost} onChange={(e) => setAiHost(e.target.value)} placeholder="host / IP"
                className="rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
              <input value={aiPort} onChange={(e) => setAiPort(e.target.value)} placeholder="port"
                className="rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
            </div>
          )}
          {aiTransport === 'stow' && (
            <input value={aiUrl} onChange={(e) => setAiUrl(e.target.value)} placeholder="https://ai-vendor/dicomweb"
              className="w-full rounded-lg bg-white/[0.03] border border-white/[0.06] px-3 py-2 text-[13px] text-slate-200" />
          )}
          <p className="text-[11px] text-slate-600">
            Dev default points at the bundled fake vendor (DICOM C-STORE <code>AI_VENDOR@ai-vendor-simulator:11115</code>).
            Set to “None” to skip the AI round-trip.
          </p>
        </div>

        {/* Security */}
        <div className="space-y-2">
          <h3 className="text-[12px] font-semibold uppercase tracking-wide text-slate-500">Ledger security (recommended)</h3>
          <label className="flex items-start gap-2 text-[13px] text-slate-300">
            <input type="checkbox" className="mt-0.5" checked={ledgerPassphraseRequired}
              onChange={(e) => setLedgerPassphraseRequired(e.target.checked)} />
            <span>
              Require an operator PIN to open the local PHI ledger
              <span className="block text-[11px] text-slate-600">
                Envelope-encrypts the ledger key with a numeric PIN (min 4 digits) set at the edge on
                first run. The agent &amp; <code>rshield ledger</code> then require it. The PIN is never in this package.
              </span>
              <span className="block text-[11px] text-amber-500/80 mt-1">
                Leave on for attended edges. Turn off only for fully-unattended servers — where you’d
                supply <code>RS_LEDGER_PASSPHRASE</code>, which is weaker.
              </span>
            </span>
          </label>
        </div>

        {/* Action */}
        <div className="flex items-center gap-3 pt-2">
          <button onClick={generate} disabled={!canBuild || status === 'building'}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-[13px] font-medium text-white disabled:opacity-40 hover:bg-indigo-500 transition-colors">
            {status === 'building' ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
            Generate &amp; Download
          </button>
          {status === 'done' && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-emerald-400">
              <CheckCircle2 className="h-4 w-4" /> Package downloaded
            </span>
          )}
          {status === 'error' && (
            <span className="inline-flex items-center gap-1.5 text-[12px] text-rose-400">
              <AlertTriangle className="h-4 w-4" /> {error}
            </span>
          )}
        </div>
      </div>
    </section>
  );
}
