'use client';

import { useState, useEffect, useRef } from 'react';
import useSWR from 'swr';
import Link from 'next/link';
import { apiFetch, fetcher } from '@/lib/api-client';
import {
  Terminal, Server, ShieldCheck, Loader2, AlertTriangle,
  Cpu, Package, Copy, Check, Clock, Plus, Shield, Info,
} from 'lucide-react';

/**
 * Info icon with a custom, instant hover/focus tooltip.
 *
 * Uses CSS group-hover (and focus-within for keyboard/touch) instead of the
 * browser's native `title` attribute, which has a ~1s delay and no styling.
 * The popover appears immediately and is themed to match the dashboard.
 */
function InfoTip({ text }: { text: string }) {
  return (
    <span className="group relative inline-flex align-middle">
      <button
        type="button"
        aria-label={text}
        className="inline-flex cursor-help text-slate-400 hover:text-violet-600 focus:text-violet-600 focus:outline-none transition-colors"
      >
        <Info className="h-3.5 w-3.5" />
      </button>
      <span
        role="tooltip"
        className="pointer-events-none absolute left-1/2 bottom-full z-20 mb-2 w-56 -translate-x-1/2
                   rounded-lg bg-slate-800 px-3 py-2 text-[11px] font-normal normal-case tracking-normal
                   leading-relaxed text-white shadow-lg opacity-0 invisible
                   transition-opacity duration-100
                   group-hover:opacity-100 group-hover:visible
                   group-focus-within:opacity-100 group-focus-within:visible"
      >
        {text}
        {/* little arrow */}
        <span className="absolute left-1/2 top-full -translate-x-1/2 -mt-px border-4 border-transparent border-t-slate-800" />
      </span>
    </span>
  );
}

const AI_TRANSPORTS = [
  { value: 'none', label: "None — don't forward" },
  { value: 'cstore', label: 'DICOM' },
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

// ─────────────────────────────────────────────────────────────────────────────
// ⚠️ TEMPORARY TEST DEFAULTS — REMOVE BEFORE PRODUCTION RELEASE ⚠️
//
// These prefill the form with the team's shared Tailscale/Orthanc test pipeline
// (see llm-dicom-vendor/GUIDE-orthanc-and-ai-vendor.md) so testers don't retype
// the same values for every edge build. They are NOT sensible production
// defaults — a real hospital sets its own PACS/AI endpoints.
//
//   • PACS   → shared Orthanc test PACS (re-identified results return here)
//   • AI     → LLM AI vendor over Tailscale (anonymised studies forwarded here).
//              ai.host is the vendor host's `tailscale ip -4` and changes if the
//              vendor moves machines — update it here when that happens.
//
// To remove later: delete this block and restore the original empty/neutral
// useState initialisers (siteName '', pacs '', aiHost localhost-or-empty, etc.).
// ─────────────────────────────────────────────────────────────────────────────
// Typed as plain strings (no `as const`) so the useState setters that also
// receive arbitrary user/destination values type-check cleanly.
const TEST_DEFAULTS: {
  siteName: string;
  pacs: { ae: string; host: string; port: string };
  ai: { transport: string; ae: string; host: string; port: string };
} = {
  siteName: 'general-hospital',
  pacs: { ae: 'ORTHANC', host: '43.204.219.199', port: '4242' },
  ai:   { transport: 'cstore', ae: 'LLM_VENDOR', host: '100.102.159.70', port: '11120' },
};

type OsTab = 'mac_arm64' | 'mac_intel' | 'linux' | 'windows';

const OS_TABS: { value: OsTab; label: string }[] = [
  { value: 'mac_arm64', label: 'macOS (Apple Silicon)' },
  { value: 'mac_intel', label: 'macOS (Intel)' },
  { value: 'linux',     label: 'Linux' },
  { value: 'windows',   label: 'Windows' },
];

/**
 * Best-effort guess of the visitor's OS from the browser, used to pre-select the
 * matching install-command tab. The user can always switch tabs manually.
 *
 * Caveat: browsers can't reliably tell Apple Silicon from Intel Macs (both report
 * "MacIntel"), so any Mac defaults to Apple Silicon — the common case for recent
 * hardware. Returns null when undetectable (SSR / unknown UA) so the caller keeps
 * its existing default.
 */
function detectOsTab(): OsTab | null {
  if (typeof navigator === 'undefined') return null;
  const ua = `${navigator.userAgent} ${navigator.platform ?? ''}`.toLowerCase();
  if (ua.includes('win')) return 'windows';
  // Check Mac before Linux: "X11; Linux" never matches mac, but iPadOS reports
  // as Mac — treating it as macOS arm64 is the closest sensible mapping.
  if (ua.includes('mac') || ua.includes('iphone') || ua.includes('ipad')) return 'mac_arm64';
  if (ua.includes('linux') || ua.includes('x11')) return 'linux';
  return null;
}

const inputCls = 'w-full rounded-lg bg-white border border-slate-300 px-3 py-2 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-violet-500 focus:ring-2 focus:ring-violet-500/30';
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
  // NOTE: siteName seeded from TEST_DEFAULTS (temporary — see block at top).
  const [siteName, setSiteName]     = useState(TEST_DEFAULTS.siteName);
  // Human-friendly name for this CLI build, shown against each study it reports.
  const [cliName, setCliName]       = useState('');
  // Default to the platform's configured public gateway URL — the same one the
  // rest of the dashboard uses for every API call (baked in at build time from
  // NEXT_PUBLIC_API_URL). On deploy, set NEXT_PUBLIC_API_URL in .env and this is
  // correct automatically; still editable for non-standard setups.
  const [gatewayUrl, setGatewayUrl] = useState(
    process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000',
  );

  // ── Anonymisation fields ──────────────────────────────────────────────────
  // NOTE: PACS seeded from TEST_DEFAULTS (temporary — see block at top).
  const [pacsAe, setPacsAe]         = useState(TEST_DEFAULTS.pacs.ae);
  const [pacsHost, setPacsHost]     = useState(TEST_DEFAULTS.pacs.host);
  const [pacsPort, setPacsPort]     = useState(TEST_DEFAULTS.pacs.port);
  const [edgeAe, setEdgeAe]         = useState('RS_EDGE');
  const [edgePort, setEdgePort]     = useState('11119');
  // Study input source: receive from a PACS (C-STORE) or watch a local folder.
  const [inputSource, setInputSource] = useState<'pacs' | 'local'>('pacs');
  const [watchFolder, setWatchFolder] = useState('');
  // Optional local folder where anonymised output is also written (local mode).
  const [outputFolder, setOutputFolder] = useState('');
  const [selectedProfile, setSelectedProfile] = useState<string>('');

  useEffect(() => {
    if (profiles.length > 0 && !selectedProfile) {
      setSelectedProfile(profiles[0].name);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profiles]);

  // '__manual__' = type the AI destination by hand; otherwise the id (as a
  // string) of a saved destination from the AI Destinations tab.
  const [selectedDest, setSelectedDest] = useState<string>(MANUAL_DEST);
  // NOTE: AI destination seeded from TEST_DEFAULTS (temporary — see block at top).
  // ai.host is the vendor's Tailscale IP and may need updating per host machine.
  const [aiTransport, setAiTransport]   = useState<string>(TEST_DEFAULTS.ai.transport);
  const [aiAe, setAiAe]                 = useState(TEST_DEFAULTS.ai.ae);
  const [aiHost, setAiHost]             = useState(TEST_DEFAULTS.ai.host);
  const [aiPort, setAiPort]             = useState(TEST_DEFAULTS.ai.port);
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
  // 11121 (not 11120) so it never collides with the Edge listen port (11119) or
  // the AI vendor port (11120) when the gate runs on the same host.
  const [gatePort, setGatePort] = useState('11121');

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
        cli_name:    cliName.trim() || undefined,
        gateway_url: gatewayUrl,
        mode_anon:   modeAnon,
        mode_gate:   modeGate,
      };

      if (modeAnon) {
        Object.assign(body, {
          input_source:     inputSource,
          watch_folder:     inputSource === 'local' ? (watchFolder.trim() || undefined) : undefined,
          output_folder:    inputSource === 'local' ? (outputFolder.trim() || undefined) : undefined,
          edge_ae:          edgeAe,
          edge_listen_port: Number(edgePort),
          pacs: inputSource === 'pacs' && pacsAe && pacsHost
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
      if (!res.ok) {
        // Surface the gateway's reason (FastAPI `detail`, or our `error.message`)
        // instead of a bare status code.
        const body = await res.json().catch(() => null);
        const detail = body?.detail ?? body?.error?.message;
        throw new Error(detail ? `${detail}` : `Failed to generate commands (${res.status})`);
      }

      const data = await res.json();
      setCommands({ mac_arm64: data.mac_arm64, mac_intel: data.mac_intel, linux: data.linux, windows: data.windows });
      // Auto-select the tab matching the visitor's OS so they don't have to hunt
      // for it; falls back to the current tab when the OS can't be detected.
      const detected = detectOsTab();
      if (detected) setActiveTab(detected);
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
    (!modeAnon || selectedProfile) &&
    // Local input source requires a watch folder path.
    (!modeAnon || inputSource !== 'local' || watchFolder.trim()),
  );

  return (
    <section className="mb-10">
      <div className="flex items-center gap-3 mb-4">
        <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-violet-50 ring-1 ring-inset ring-violet-600/15">
          <Package className="h-4 w-4 text-violet-600" />
        </div>
        <div>
          <h2 className="text-[15px] font-semibold text-slate-900">CLI Setup</h2>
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
              modeAnon ? 'border-violet-500/40 bg-violet-50' : 'border-slate-200 bg-white hover:border-slate-300'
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
              modeGate ? 'border-violet-500/40 bg-violet-50' : 'border-slate-200 bg-white hover:border-slate-300'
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
                <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                  Site name
                  <InfoTip text="A short identifier for this hospital/edge (e.g. general-hospital). Used to label the edge in the dashboard; lowercase, no spaces." />
                </label>
                <input
                  value={siteName} onChange={(e) => setSiteName(e.target.value)}
                  placeholder="e.g. general-hospital"
                  className={inputCls}
                />
              </div>

              <div>
                <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                  CLI name
                  <InfoTip text="A friendly name for this specific CLI build (e.g. 'ER Scanner Edge'). Shown against every study this CLI reports, so you can tell which edge a study came from. Optional." />
                </label>
                <input
                  value={cliName} onChange={(e) => setCliName(e.target.value)}
                  placeholder="e.g. ER Scanner Edge"
                  className={inputCls}
                />
              </div>

              <div>
                <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                  Platform gateway URL
                  <InfoTip text="The public address of the RadiantShield platform the edge phones home to. Defaults to this dashboard's configured gateway; change only for a non-standard endpoint." />
                </label>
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
              <div className="space-y-4 rounded-xl border border-violet-200 bg-violet-50/40 p-4">
                <div className={sectionHeadCls + ' text-violet-600'}>
                  <ShieldCheck className="h-3.5 w-3.5" /> Anonymisation Engine
                </div>

                {/* Study input source: PACS C-STORE vs local watched folder */}
                <div>
                  <div className={sectionHeadCls + ' mb-2'}>
                    <Server className="h-3 w-3" /> Study input source
                    <InfoTip text="Where this edge gets studies from. PACS: listen for C-STORE pushes from a hospital PACS. Local folder: watch a folder on this machine and anonymise any DICOM/ZIP dropped in." />
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <label className={`flex items-start gap-2 rounded-lg bg-white px-3 py-2 ring-1 ring-inset cursor-pointer transition-colors ${inputSource === 'pacs' ? 'ring-violet-400' : 'ring-slate-200 hover:ring-slate-300'}`}>
                      <input type="radio" name="input_source" checked={inputSource === 'pacs'} onChange={() => setInputSource('pacs')} className="mt-0.5" />
                      <span>
                        <span className="block text-[13px] font-medium text-slate-800">PACS</span>
                        <span className="block text-[11px] text-slate-500">Receive studies pushed from a hospital PACS.</span>
                      </span>
                    </label>
                    <label className={`flex items-start gap-2 rounded-lg bg-white px-3 py-2 ring-1 ring-inset cursor-pointer transition-colors ${inputSource === 'local' ? 'ring-violet-400' : 'ring-slate-200 hover:ring-slate-300'}`}>
                      <input type="radio" name="input_source" checked={inputSource === 'local'} onChange={() => setInputSource('local')} className="mt-0.5" />
                      <span>
                        <span className="block text-[13px] font-medium text-slate-800">Local folder</span>
                        <span className="block text-[11px] text-slate-500">Watch a folder; anonymise files dropped in.</span>
                      </span>
                    </label>
                  </div>
                </div>

                {/* Local watch + destination folders (only when input source is local) */}
                {inputSource === 'local' && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                      <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                        Watch folder path
                        <InfoTip text="Absolute path on the edge machine. The CLI runs continuously and anonymises any DICOM or .zip dropped into this folder. Created automatically if it doesn't exist." />
                      </label>
                      <input
                        value={watchFolder} onChange={(e) => setWatchFolder(e.target.value)}
                        placeholder="e.g. /data/radiantshield/incoming"
                        className={inputCls}
                      />
                    </div>
                    <div>
                      <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                        Destination folder <span className="text-slate-400 normal-case font-normal">(optional)</span>
                        <InfoTip text="Absolute path on the edge machine where a copy of each anonymised (PHI-free) study is saved, under <folder>/<alias_id>/. Leave blank to only upload to the platform. Created automatically if it doesn't exist." />
                      </label>
                      <input
                        value={outputFolder} onChange={(e) => setOutputFolder(e.target.value)}
                        placeholder="e.g. /data/radiantshield/anonymised"
                        className={inputCls}
                      />
                    </div>
                  </div>
                )}

                {inputSource === 'pacs' && (<>
                {/* PACS */}
                <div>
                  <div className={sectionHeadCls + ' mb-2'}>
                    <Server className="h-3 w-3" /> Hospital PACS (for return-to-PACS)
                    <InfoTip text="The hospital PACS that re-identified results are sent back to via DICOM C-STORE. Enter its AE title, host/IP, and port. Leave blank if the edge should not return studies to a PACS." />
                  </div>
                  <div className="grid grid-cols-3 gap-3">
                    <div>
                      <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                        AE title
                        <InfoTip text="The DICOM Application Entity title of the hospital PACS that results return to (e.g. ORTHANC)." />
                      </label>
                      <input value={pacsAe}   onChange={(e) => setPacsAe(e.target.value)}   placeholder="e.g. ORTHANC"
                        className={inputCls} />
                    </div>
                    <div>
                      <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                        Host / IP
                        <InfoTip text="Hostname or IP address of the hospital PACS server." />
                      </label>
                      <input value={pacsHost} onChange={(e) => setPacsHost(e.target.value)} placeholder="e.g. 43.204.219.199"
                        className={inputCls} />
                    </div>
                    <div>
                      <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                        Port
                        <InfoTip text="DICOM port the PACS listens on (Orthanc default: 4242)." />
                      </label>
                      <input value={pacsPort} onChange={(e) => setPacsPort(e.target.value)} placeholder="e.g. 4242"
                        className={inputCls} />
                    </div>
                  </div>
                </div>

                {/* Edge AE */}
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                      Edge AE title
                      <InfoTip text="The DICOM Application Entity title the edge listens as. Your PACS uses this to send studies to the edge. Max 16 characters." />
                    </label>
                    <input
                      value={edgeAe} onChange={(e) => setEdgeAe(e.target.value)} maxLength={16}
                      className={inputCls}
                    />
                    <p className="mt-1 text-[11px] text-slate-500">Max 16 chars (DICOM limit)</p>
                  </div>
                  <div>
                    <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                      Edge listen port
                      <InfoTip text="The TCP port the edge's C-STORE listener binds to (also where AI results return). Must be open on the edge machine and reachable by your PACS." />
                    </label>
                    <input
                      value={edgePort} onChange={(e) => setEdgePort(e.target.value)}
                      placeholder="e.g. 11119"
                      className={inputCls}
                    />
                  </div>
                </div>
                </>)}

                {/* Profiles */}
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <div className={sectionHeadCls}>
                      <ShieldCheck className="h-3 w-3" /> Anonymisation profile to bake
                      <InfoTip text="The de-identification ruleset baked into this edge. Studies are anonymised per this profile before leaving the hospital. Manage profiles in the Profiles tab." />
                    </div>
                    <Link
                      href="/ai-routing/profiles"
                      className="flex items-center gap-1 text-[11px] font-medium text-violet-600 hover:text-violet-500 transition-colors"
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
                      <InfoTip text="Where anonymised studies are forwarded for AI analysis. Pick a saved destination or enter one manually. Leave transport as 'None' to skip forwarding." />
                    </div>
                    <Link
                      href="/ai-routing/destinations"
                      className="flex items-center gap-1 text-[11px] font-medium text-violet-600 hover:text-violet-500 transition-colors"
                    >
                      <Plus className="h-3 w-3" />
                      Add Destination
                    </Link>
                  </div>
                  <div className="space-y-3">
                    {/* Pick a saved destination (from the AI Destinations tab) or
                        enter one manually. Picking one fills the fields below. */}
                    <div>
                      <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                        Use a saved destination
                        <InfoTip text="Pick a destination saved in the AI Destinations tab to auto-fill the fields below, or choose 'Enter manually…' to type them here." />
                      </label>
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
                        <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                          Transport protocol
                          <InfoTip text="How anonymised studies reach the AI vendor: DICOM C-STORE (AE/host/port) or DICOMweb STOW-RS (HTTPS URL). 'None' disables forwarding." />
                        </label>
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
                        <InfoTip text="When on, anonymised studies wait for manual approval in the dashboard before being forwarded to the AI vendor. When off, they forward automatically." />
                      </label>
                    </div>
                    {aiTransport === 'cstore' && (
                      <div className="grid grid-cols-3 gap-3">
                        <div>
                          <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                            AE title
                            <InfoTip text="The DICOM AE title of the AI vendor that receives anonymised studies (e.g. LLM_VENDOR)." />
                          </label>
                          <input value={aiAe}   onChange={(e) => setAiAe(e.target.value)}   placeholder="e.g. LLM_VENDOR"
                            disabled={destLocked} className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')} />
                        </div>
                        <div>
                          <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                            Host / IP
                            <InfoTip text="Hostname or IP of the AI vendor. For the Tailscale test vendor this is the host's `tailscale ip -4` address." />
                          </label>
                          <input value={aiHost} onChange={(e) => setAiHost(e.target.value)} placeholder="e.g. 100.102.159.70"
                            disabled={destLocked} className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')} />
                        </div>
                        <div>
                          <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                            Port
                            <InfoTip text="DICOM C-STORE port the AI vendor listens on (LLM vendor default: 11120)." />
                          </label>
                          <input value={aiPort} onChange={(e) => setAiPort(e.target.value)} placeholder="e.g. 11120"
                            disabled={destLocked} className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')} />
                        </div>
                      </div>
                    )}
                    {aiTransport === 'stow' && (
                      <div>
                        <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                          DICOMweb STOW-RS URL
                          <InfoTip text="The HTTPS endpoint the edge POSTs anonymised studies to via DICOMweb STOW-RS." />
                        </label>
                        <input value={aiUrl} onChange={(e) => setAiUrl(e.target.value)}
                          placeholder="https://ai-vendor/dicomweb"
                          disabled={destLocked} className={inputCls + (destLocked ? ' opacity-60 cursor-not-allowed' : '')} />
                      </div>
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
              <div className="space-y-4 rounded-xl border border-violet-200 bg-violet-50/40 p-4">
                <div className={sectionHeadCls + ' text-violet-600'}>
                  <Shield className="h-3.5 w-3.5" /> Assurance Gate
                </div>
                <p className="text-[12px] text-slate-500">
                  A separate C-STORE listener that accepts already-anonymised DICOMs and verifies
                  no PHI remains. Reports pass/fail results back to the dashboard.
                </p>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                      Gate AE title
                      <InfoTip text="The DICOM AE title the Assurance Gate listens as. Send already-anonymised studies here to verify no PHI remains. Max 16 characters." />
                    </label>
                    <input
                      value={gateAe} onChange={(e) => setGateAe(e.target.value)} maxLength={16}
                      className={inputCls}
                    />
                    <p className="mt-1 text-[11px] text-slate-500">Max 16 chars (DICOM limit)</p>
                  </div>
                  <div>
                    <label className={labelCls + ' inline-flex items-center gap-1.5'}>
                      Gate listen port
                      <InfoTip text="The TCP port the Assurance Gate's C-STORE listener binds to. Must differ from the Edge listen port if both run on the same machine." />
                    </label>
                    <input
                      value={gatePort} onChange={(e) => setGatePort(e.target.value)}
                      placeholder="e.g. 11121"
                      className={inputCls}
                    />
                  </div>
                </div>
                <div className="rounded-lg bg-violet-50 border border-violet-200 px-3 py-2.5 text-[11px] text-violet-700 leading-relaxed">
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
                className="inline-flex items-center gap-2 rounded-lg bg-gradient-to-r from-violet-600 to-indigo-600 px-4 py-2 text-[13px] font-medium text-white shadow-md shadow-violet-500/20 disabled:opacity-40 disabled:shadow-none hover:from-violet-500 hover:to-indigo-500 transition-all"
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

                {/* Tab bar + command share one dark panel so the OS selector
                    carries the same visual weight as the command, not a pale
                    strip floating above a black bar. */}
                <div className="bg-slate-900">
                  <div className="flex flex-wrap items-center gap-2 px-4 pt-3.5 pb-3 border-b border-white/10">
                    <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 mr-1">
                      OS
                    </span>
                    {OS_TABS.map((tab) => {
                      const selected = activeTab === tab.value;
                      return (
                        <button
                          key={tab.value}
                          onClick={() => { setActiveTab(tab.value); setCopied(false); }}
                          aria-pressed={selected}
                          className={`px-3.5 py-1.5 rounded-lg text-[12.5px] font-semibold transition-all ${
                            selected
                              ? 'bg-gradient-to-r from-violet-500 to-indigo-500 text-white shadow-sm shadow-violet-500/30'
                              : 'bg-white/5 text-slate-300 hover:bg-white/10 hover:text-white'
                          }`}
                        >
                          {tab.label}
                        </button>
                      );
                    })}
                  </div>

                  <div className="relative p-4">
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
