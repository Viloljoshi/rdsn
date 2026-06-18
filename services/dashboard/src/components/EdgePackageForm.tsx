'use client';

import { useState, useEffect, useRef } from 'react';
import useSWR from 'swr';
import Link from 'next/link';
import { apiFetch, fetcher } from '@/lib/api-client';
import {
  Terminal, Server, ShieldCheck, Loader2, AlertTriangle,
  Cpu, Package, Copy, Check, Clock, Plus, Shield,
} from 'lucide-react';

const AI_TRANSPORTS = [
  { value: 'none', label: "None — don't forward" },
  { value: 'cstore', label: 'DICOM C-STORE' },
  { value: 'stow', label: 'DICOMweb STOW-RS' },
];

interface ProfileRow {
  id: number;
  name: string;
  base_profile: string | null;
  tag_actions: Record<string, string>;
}

interface DestinationRow {
  id: number;
  name: string;
  protocol: string;           // 'cstore' | 'dicomweb' | 'rest'
  endpoint_url: string | null;
  ae_title: string | null;
  host: string | null;
  port: number | null;
  enabled: boolean;
}

// Sentinel value for the "type it manually" choice in the destination picker.
const MANUAL_DEST = '__manual__';

type OsTab = 'mac_arm64' | 'mac_intel' | 'linux' | 'windows';

const OS_TABS: { value: OsTab; label: string }[] = [
  { value: 'mac_arm64', label: 'macOS (Apple Silicon)' },
  { value: 'mac_intel', label: 'macOS (Intel)' },
  { value: 'linux',     label: 'Linux' },
  { value: 'windows',   label: 'Windows' },
];

const inputCls = 'w-full rounded-lg bg-white border border-slate-300 px-3 py-2 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-teal-500 focus:ring-2 focus:ring-teal-500/30';
const labelCls = 'block text-[12px] font-medium text-slate-600 mb-1';
const sectionHeadCls = 'flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wider text-slate-500';

/**
 * The edge-CLI install command form — the primary action of the Configuration page.
 *
 * Step 1: User selects which modes to enable (anonymisation and/or assurance gate).
 * Step 2: Relevant config sections render in based on the selection.
 * Step 3: Generate command bakes everything into a short one-liner per OS.
 */
export function EdgePackageForm() {
  const { data: profilesData } = useSWR<{ profiles: ProfileRow[] }>('/profiles', fetcher);
  const profiles = profilesData?.profiles ?? [];

  const { data: destinationsData } = useSWR<{ destinations: DestinationRow[] }>('/destinations', fetcher);
  // Only destinations the edge CLI can forward to: enabled, and a protocol the
  // CLI supports (C-STORE → cstore, DICOMweb → stow). REST is not a CLI transport.
  const destinations = (destinationsData?.destinations ?? []).filter(
    (d) => d.enabled && (d.protocol === 'cstore' || d.protocol === 'dicomweb'),
  );

  // ── Mode selection ────────────────────────────────────────────────────────
  const [modeAnon, setModeAnon]   = useState(false);
  const [modeGate, setModeGate]   = useState(false);

  // ── Connection (always required) ──────────────────────────────────────────
  const [siteName, setSiteName]     = useState('');
  // Default to the platform's configured public gateway URL — the same one the
  // rest of the dashboard uses for every API call (baked in at build time from
  // NEXT_PUBLIC_API_URL). On deploy, set NEXT_PUBLIC_API_URL in .env and this is
  // correct automatically; still editable for non-standard setups.
  const [gatewayUrl, setGatewayUrl] = useState(
    process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000',
  );

  // ── Anonymisation fields ──────────────────────────────────────────────────
  const [pacsAe, setPacsAe]         = useState('');
  const [pacsHost, setPacsHost]     = useState('');
  const [pacsPort, setPacsPort]     = useState('11112');
  const [edgeAe, setEdgeAe]         = useState('RS_EDGE');
  const [edgePort, setEdgePort]     = useState('11119');
  const [selectedProfile, setSelectedProfile] = useState<string>('');

  useEffect(() => {
    if (profiles.length > 0 && !selectedProfile) {
      setSelectedProfile(profiles[0].name);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profiles]);

  const isLocal = typeof window !== 'undefined' && window.location.hostname === 'localhost';

  // '__manual__' = type the AI destination by hand; otherwise the id (as a
  // string) of a saved destination from the AI Destinations tab.
  const [selectedDest, setSelectedDest] = useState<string>(MANUAL_DEST);
  const [aiTransport, setAiTransport]   = useState('cstore');
  const [aiAe, setAiAe]                 = useState('AI_VENDOR');
  const [aiHost, setAiHost]             = useState(isLocal ? 'localhost' : '');
  const [aiPort, setAiPort]             = useState('11115');
  const [aiUrl, setAiUrl]               = useState('');
  const [reviewRequired, setReviewRequired]                     = useState(false);

  // When a saved destination is picked, mirror its fields into the AI inputs so
  // the same generate() payload logic works unchanged. Manual entry leaves the
  // fields editable as before.
  function applyDestination(value: string) {
    setSelectedDest(value);
    if (value === MANUAL_DEST) return;
    const dest = destinations.find((d) => String(d.id) === value);
    if (!dest) return;
    if (dest.protocol === 'dicomweb') {
      setAiTransport('stow');
      setAiUrl(dest.endpoint_url ?? '');
    } else {
      setAiTransport('cstore');
      setAiAe(dest.ae_title ?? '');
      setAiHost(dest.host ?? '');
      setAiPort(dest.port != null ? String(dest.port) : '');
    }
  }

  // Whether the AI transport/detail fields are driven by a saved destination
  // (read-only) vs. manual entry (editable).
  const destLocked = selectedDest !== MANUAL_DEST;
  const [ledgerPassphraseRequired, setLedgerPassphraseRequired] = useState(true);

  // ── Assurance Gate fields ─────────────────────────────────────────────────
  const [gateAe, setGateAe]     = useState('RS_GATE');
  const [gatePort, setGatePort] = useState('11120');

  // ── UI state ──────────────────────────────────────────────────────────────
  const [status, setStatus] = useState<'idle' | 'building' | 'done' | 'error'>('idle');
  const [error, setError]   = useState<string | null>(null);
  const [commands, setCommands] = useState<{ mac_arm64: string; mac_intel: string; linux: string; windows: string } | null>(null);
  const [activeTab, setActiveTab] = useState<OsTab>('mac_arm64');
  const [copied, setCopied] = useState(false);
  const commandsRef = useRef<HTMLDivElement>(null);

  // After commands are generated, the result panel renders below the button —
  // if it landed below the fold, smooth-scroll the minimal amount to bring the
  // whole section into view. No-op when it's already fully visible.
  useEffect(() => {
    if (!commands) return;
    const el = commandsRef.current;
    if (!el) return;
    const { top, bottom } = el.getBoundingClientRect();
    const fullyVisible = top >= 0 && bottom <= window.innerHeight;
    if (!fullyVisible) {
      el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }, [commands]);

  async function generate() {
    setStatus('building');
    setError(null);
    setCommands(null);
    try {
      const chosen = profiles.find((p) => p.name === selectedProfile);
      const body: Record<string, unknown> = {
        site_name:   siteName,
        gateway_url: gatewayUrl,
        mode_anon:   modeAnon,
        mode_gate:   modeGate,
      };

      if (modeAnon) {
        Object.assign(body, {
          edge_ae:          edgeAe,
          edge_listen_port: Number(edgePort),
          pacs: pacsAe && pacsHost
            ? { ae_title: pacsAe, host: pacsHost, port: Number(pacsPort) }
            : undefined,
          profiles: chosen
            ? { [chosen.name]: { base_profile: chosen.base_profile ?? 'strict', tag_actions: chosen.tag_actions ?? {} } }
            : {},
          default_profile: selectedProfile || undefined,
          review_required: reviewRequired,
          ledger_passphrase_required: ledgerPassphraseRequired,
          ai: aiTransport === 'none'
            ? { transport: 'none' }
            : aiTransport === 'stow'
              ? { transport: 'stow', url: aiUrl }
              : { transport: 'cstore', ae_title: aiAe, host: aiHost, port: Number(aiPort) },
        });
      }

      if (modeGate) {
        Object.assign(body, {
          gate_ae:   gateAe,
          gate_port: Number(gatePort),
        });
      }

      const res = await apiFetch('/cli/package', {
        method:  'POST',
        headers: { 'Content-Type': 'application/json' },
        body:    JSON.stringify(body),
      });
      if (!res.ok) throw new Error(`Failed to generate commands (${res.status})`);

      const data = await res.json();
      setCommands({ mac_arm64: data.mac_arm64, mac_intel: data.mac_intel, linux: data.linux, windows: data.windows });
      setStatus('done');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unknown error');
      setStatus('error');
    }
  }

  async function copyCommand() {
    if (!commands) return;
    try {
      await navigator.clipboard.writeText(commands[activeTab]);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch { /* silent */ }
  }

  const canBuild = Boolean(
    siteName.trim() &&
    gatewayUrl.trim() &&
    (modeAnon || modeGate) &&
    (!modeAnon || selectedProfile),
  );

  return (
    <section className="mb-10">
      <div className="flex items-center gap-3 mb-4">
        <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-teal-50 ring-1 ring-inset ring-teal-600/15">
          <Package className="h-4 w-4 text-teal-600" />
        </div>
        <div>
          <h2 className="text-[15px] font-semibold text-slate-900">Edge CLI Setup</h2>
          <p className="text-[12px] text-slate-500">
            Configure a hospital edge and generate a one-liner install command. Paste it into a
            terminal — it downloads the CLI, writes config, and verifies connectivity automatically.
          </p>
        </div>
      </div>

      <div className="enterprise-card p-6 space-y-6">

        {/* ── Step 1: Mode selection ─────────────────────────────────────── */}
        <div>
          <p className="text-[12px] font-semibold uppercase tracking-wider text-slate-500 mb-3">
            Select modes to enable
          </p>
          <div className="grid grid-cols-2 gap-3">
            <label className={`flex items-start gap-3 rounded-xl border px-4 py-3 cursor-pointer transition-colors ${
              modeAnon ? 'border-teal-500/40 bg-teal-50' : 'border-slate-200 bg-white hover:border-slate-300'
            }`}>
              <input
                type="checkbox" className="mt-0.5"
                checked={modeAnon} onChange={(e) => setModeAnon(e.target.checked)}
              />
              <div>
                <p className="text-[13px] font-medium text-slate-900">Anonymisation Engine</p>
                <p className="text-[11px] text-slate-500 mt-0.5">
                  Receives DICOM from PACS, anonymises PHI, forwards to AI destination.
                </p>
              </div>
            </label>

            <label className={`flex items-start gap-3 rounded-xl border px-4 py-3 cursor-pointer transition-colors ${
              modeGate ? 'border-teal-500/40 bg-teal-50' : 'border-slate-200 bg-white hover:border-slate-300'
            }`}>
              <input
                type="checkbox" className="mt-0.5"
                checked={modeGate} onChange={(e) => setModeGate(e.target.checked)}
              />
              <div>
                <p className="text-[13px] font-medium text-slate-900">Assurance Gate</p>
                <p className="text-[11px] text-slate-500 mt-0.5">
                  Receives already-anonymised DICOM and verifies no PHI remains.
                </p>
              </div>
            </label>
          </div>
        </div>

        {/* ── Step 2: Fields render in per mode ─────────────────────────── */}
        {(modeAnon || modeGate) && (
          <>
            {/* Connection — always shown when any mode is active */}
            <div className="space-y-4 pt-2">
              <div className={sectionHeadCls}>
                <Server className="h-3.5 w-3.5" /> Connection
              </div>

              <div>
                <label className={labelCls}>Site name</label>
                <input
                  value={siteName} onChange={(e) => setSiteName(e.target.value)}
                  placeholder="general-hospital"
                  className={inputCls}
                />
              </div>

              <div>
                <label className={labelCls}>Platform gateway URL</label>
                <input
                  value={gatewayUrl} onChange={(e) => setGatewayUrl(e.target.value)}
                  placeholder="https://radiantshield.example.com:8000"
                  className={inputCls}
                />
                <p className="mt-1 text-[11px] text-slate-500">
                  The edge will phone home to this URL. Defaults to the platform&apos;s configured
                  address; override only for a non-standard gateway endpoint.
                </p>
              </div>
            </div>

            {/* Anonymisation section */}
            {modeAnon && (
              <div className="space-y-4 rounded-xl border border-teal-200 bg-teal-50/40 p-4">
                <div className={sectionHeadCls + ' text-teal-600'}>
                  <ShieldCheck className="h-3.5 w-3.5" /> Anonymisation Engine
                </div>

                {/* PACS */}
                <div>
                  <div className={sectionHeadCls + ' mb-2'}>
                    <Server className="h-3 w-3" /> Hospital PACS (for return-to-PACS)
                  </div>
                  <div className="grid grid-cols-3 gap-3">
                    <input value={pacsAe}   onChange={(e) => setPacsAe(e.target.value)}   placeholder="AE title (HOROS)"
                      className={inputCls} />
                    <input value={pacsHost} onChange={(e) => setPacsHost(e.target.value)} placeholder="host / IP"
                      className={inputCls} />
                    <input value={pacsPort} onChange={(e) => setPacsPort(e.target.value)} placeholder="port"
                      className={inputCls} />
                  </div>
                </div>

                {/* Edge AE */}
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className={labelCls}>Edge AE title</label>
                    <input
                      value={edgeAe} onChange={(e) => setEdgeAe(e.target.value)} maxLength={16}
                      className={inputCls}
                    />
                    <p className="mt-1 text-[11px] text-slate-500">Max 16 chars (DICOM limit)</p>
                  </div>
                  <div>
                    <label className={labelCls}>Edge listen port</label>
                    <input
                      value={edgePort} onChange={(e) => setEdgePort(e.target.value)}
                      placeholder="11119"
                      className={inputCls}
                    />
                  </div>
                </div>

                {/* Profiles */}
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <div className={sectionHeadCls}>
                      <ShieldCheck className="h-3 w-3" /> Anonymisation profile to bake
                    </div>
                    <Link
                      href="/ai-routing/profiles"
                      className="flex items-center gap-1 text-[11px] font-medium text-teal-600 hover:text-teal-500 transition-colors"
                    >
                      <Plus className="h-3 w-3" />
                      Add Profile
                    </Link>
                  </div>
                  <div className="space-y-2">
                    {profiles.map((p) => (
                      <label
                        key={p.id}
                        className="flex items-center gap-3 rounded-lg bg-white px-3 py-2 ring-1 ring-inset ring-slate-200 cursor-pointer hover:ring-slate-300 transition-colors"
                      >
                        <input
                          type="radio" name="profile"
                          checked={selectedProfile === p.name}
                          onChange={() => setSelectedProfile(p.name)}
                        />
                        <span className="text-[13px] text-slate-800">{p.name}</span>
                      </label>
                    ))}
                    {profiles.length === 0 && (
                      <p className="text-[12px] text-slate-500">No profiles configured yet.</p>
                    )}
                  </div>
                </div>

                {/* AI destination */}
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <div className={sectionHeadCls}>
                      <Cpu className="h-3 w-3" /> AI destination{' '}
                      <span className="text-slate-400 normal-case font-normal">(optional)</span>
                    </div>
                    <Link
                      href="/ai-routing/destinations"
                      className="flex items-center gap-1 text-[11px] font-medium text-teal-600 hover:text-teal-500 transition-colors"
                    >
                      <Plus className="h-3 w-3" />
                      Add Destination
                    </Link>
                  </div>
                  <div className="space-y-3">
                    {/* Pick a saved destination (from the AI Destinations tab) or
                        enter one manually. Picking one fills the fields below. */}
                    <div>
                      <label className={labelCls}>Use a saved destination</label>
                      <select
                        value={selectedDest}
                        onChange={(e) => applyDestination(e.target.value)}
                        className={inputCls}
                      >
                        <option value={MANUAL_DEST}>Enter manually…</option>
                        {destinations.map((d) => (
                          <option key={d.id} value={String(d.id)}>
                            {d.name} ({d.protocol === 'dicomweb' ? 'STOW-RS' : 'C-STORE'})
                          </option>
                        ))}
                      </select>
                      {destinations.length === 0 && (
                        <p className="mt-1 text-[11px] text-slate-500">
                          No saved destinations yet — add one in the AI Destinations tab, or enter details manually below.
                        </p>
                      )}
                    </div>

                    <div className="grid grid-cols-2 gap-3">
                      <div>
                        <label className={labelCls}>Forward transport</label>
                        <select
                          value={aiTransport} onChange={(e) => setAiTransport(e.target.value)}
                          disabled={destLocked}
                          className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')}
                        >
                          {AI_TRANSPORTS.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                        </select>
                      </div>
                      <label className="flex items-end gap-2 pb-2 text-[12px] text-slate-700">
                        <input
                          type="checkbox" checked={reviewRequired}
                          onChange={(e) => setReviewRequired(e.target.checked)}
                        />
                        Require review before forwarding
                      </label>
                    </div>
                    {aiTransport === 'cstore' && (
                      <div className="grid grid-cols-3 gap-3">
                        <input value={aiAe}   onChange={(e) => setAiAe(e.target.value)}   placeholder="AI AE title"
                          disabled={destLocked} className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')} />
                        <input value={aiHost} onChange={(e) => setAiHost(e.target.value)} placeholder="host / IP"
                          disabled={destLocked} className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')} />
                        <input value={aiPort} onChange={(e) => setAiPort(e.target.value)} placeholder="port"
                          disabled={destLocked} className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')} />
                      </div>
                    )}
                    {aiTransport === 'stow' && (
                      <input value={aiUrl} onChange={(e) => setAiUrl(e.target.value)}
                        placeholder="https://ai-vendor/dicomweb"
                        disabled={destLocked} className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')} />
                    )}
                    {destLocked && (
                      <p className="text-[11px] text-slate-500">
                        Fields are populated from the saved destination. Choose “Enter manually…” to override.
                      </p>
                    )}
                  </div>
                </div>

                {/* Security */}
                <div className="space-y-2">
                  <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                    Ledger security
                  </p>
                  <label className="flex items-start gap-2 text-[13px] text-slate-700">
                    <input
                      type="checkbox" className="mt-0.5"
                      checked={ledgerPassphraseRequired}
                      onChange={(e) => setLedgerPassphraseRequired(e.target.checked)}
                    />
                    <span>
                      Require an operator PIN to open the local PHI ledger
                      <span className="block text-[11px] text-slate-500">
                        Envelope-encrypts the ledger key with a numeric PIN (min 4 digits) set at the edge on
                        first run. The PIN is never in this package.
                      </span>
                      <span className="block text-[11px] text-amber-600 mt-1">
                        Leave on for attended edges. Turn off only for fully-unattended servers (supply{' '}
                        <code>RS_LEDGER_PASSPHRASE</code> env var instead).
                      </span>
                    </span>
                  </label>
                </div>

              </div>
            )}

            {/* Assurance Gate section */}
            {modeGate && (
              <div className="space-y-4 rounded-xl border border-teal-200 bg-teal-50/40 p-4">
                <div className={sectionHeadCls + ' text-teal-600'}>
                  <Shield className="h-3.5 w-3.5" /> Assurance Gate
                </div>
                <p className="text-[12px] text-slate-500">
                  A separate C-STORE listener that accepts already-anonymised DICOMs and verifies
                  no PHI remains. Reports pass/fail results back to the dashboard.
                </p>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className={labelCls}>Gate AE title</label>
                    <input
                      value={gateAe} onChange={(e) => setGateAe(e.target.value)} maxLength={16}
                      className={inputCls}
                    />
                    <p className="mt-1 text-[11px] text-slate-500">Max 16 chars (DICOM limit)</p>
                  </div>
                  <div>
                    <label className={labelCls}>Gate listen port</label>
                    <input
                      value={gatePort} onChange={(e) => setGatePort(e.target.value)}
                      placeholder="11120"
                      className={inputCls}
                    />
                  </div>
                </div>
                <div className="rounded-lg bg-teal-50 border border-teal-200 px-3 py-2.5 text-[11px] text-teal-700 leading-relaxed">
                  After install, start the gate with:{' '}
                  <code className="font-mono">rshield gate start</code>. It runs independently of the
                  anonymisation agent on the port above.
                </div>
              </div>
            )}

            {/* Generate button */}
            <div className="flex items-center gap-3 pt-2">
              <button
                onClick={generate}
                disabled={!canBuild || status === 'building'}
                className="inline-flex items-center gap-2 rounded-lg bg-gradient-to-r from-teal-600 to-cyan-600 px-4 py-2 text-[13px] font-medium text-white shadow-md shadow-teal-500/20 disabled:opacity-40 disabled:shadow-none hover:from-teal-500 hover:to-cyan-500 transition-all"
              >
                {status === 'building'
                  ? <Loader2 className="h-4 w-4 animate-spin" />
                  : <Terminal className="h-4 w-4" />
                }
                Generate Install Command
              </button>
              {status === 'error' && (
                <span className="inline-flex items-center gap-1.5 text-[12px] text-rose-400">
                  <AlertTriangle className="h-4 w-4" /> {error}
                </span>
              )}
            </div>

            {/* Generated commands panel */}
            {commands && (
              <div ref={commandsRef} className="mt-4 scroll-mt-6 rounded-xl border border-slate-200 overflow-hidden">
                <div className="flex items-center gap-2 px-4 py-2.5 bg-amber-50 border-b border-amber-200">
                  <Clock className="h-3.5 w-3.5 text-amber-500 shrink-0" />
                  <p className="text-[12px] text-amber-700">
                    Commands expire in <span className="font-semibold">15 minutes</span> and are{' '}
                    <span className="font-semibold">single-use</span>. Generate fresh ones before each install.
                  </p>
                </div>

                <div className="flex border-b border-slate-200 bg-slate-50">
                  {OS_TABS.map((tab) => (
                    <button
                      key={tab.value}
                      onClick={() => { setActiveTab(tab.value); setCopied(false); }}
                      className={`px-4 py-2 text-[12px] font-medium transition-colors ${
                        activeTab === tab.value
                          ? 'text-teal-600 border-b-2 border-teal-500 bg-white'
                          : 'text-slate-500 hover:text-slate-700'
                      }`}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>

                <div className="relative p-4 bg-slate-900">
                  <pre className="text-[12px] text-emerald-300 font-mono whitespace-pre-wrap break-all leading-relaxed pr-10">
                    {commands[activeTab]}
                  </pre>
                  <button
                    onClick={copyCommand}
                    title="Copy command"
                    className="absolute top-3 right-3 p-1.5 rounded-md hover:bg-white/10 transition-colors text-slate-400 hover:text-white"
                  >
                    {copied
                      ? <Check className="h-4 w-4 text-emerald-400" />
                      : <Copy className="h-4 w-4" />
                    }
                  </button>
                </div>

                <div className="px-4 py-3 bg-slate-50 border-t border-slate-200">
                  <p className="text-[11px] text-slate-500 leading-relaxed">
                    {activeTab === 'windows'
                      ? 'Open Command Prompt or PowerShell as your regular user (not Administrator) and paste the command above.'
                      : activeTab === 'mac_arm64'
                      ? 'For Apple Silicon Macs (M1/M2/M3/M4). Open Terminal and paste the command above.'
                      : activeTab === 'mac_intel'
                      ? 'For Intel Macs. Open Terminal and paste the command above.'
                      : 'Open Terminal and paste the command above.'
                    }
                    {' '}It will download the rshield binary, verify its checksum, write config to{' '}
                    {activeTab === 'windows' ? '%USERPROFILE%\\.radiantshield\\' : '~/.radiantshield/'},
                    and run connectivity checks automatically.
                    {modeGate && (
                      <> Once installed, run <code className="font-mono">rshield gate start</code> to start the Assurance Gate.</>
                    )}
                  </p>
                </div>
              </div>
            )}
          </>
        )}

        {/* Placeholder when nothing is selected */}
        {!modeAnon && !modeGate && (
          <p className="text-[12px] text-slate-500 text-center py-4">
            Select at least one mode above to configure and generate an install command.
          </p>
        )}
      </div>
    </section>
  );
}
