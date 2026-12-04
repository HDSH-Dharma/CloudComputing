"use client";

import { useEffect, useState, type FormEvent } from "react";

type AgentConfig = { url: string; token: string };
type AgentStatus = "unknown" | "checking" | "running" | "offline";
const card = "rounded-2xl border border-[#343b43] bg-[#232a32] p-5 shadow-[0_14px_40px_-28px_#000]";

export function MonitoringControls({ printerId, printerName }: { printerId: string; printerName: string }) {
  const [config, setConfig] = useState<AgentConfig>({ url: "http://127.0.0.1:8765", token: "" });
  const [status, setStatus] = useState<AgentStatus>("unknown");
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  function updateCameraPreviewState(active: boolean) {
    window.localStorage.setItem(`filamentiq-monitoring-active:${printerId}`, String(active));
  }

  useEffect(() => {
    const saved = window.localStorage.getItem("filamentiq-monitor-agent");
    if (saved) {
      try {
        const parsed = JSON.parse(saved) as AgentConfig;
        setConfig(parsed);
        if (parsed.url && parsed.token) void requestStatus(parsed);
      } catch { window.localStorage.removeItem("filamentiq-monitor-agent"); }
    }
  }, []);

  async function requestStatus(nextConfig = config) {
    if (!nextConfig.url || !nextConfig.token) { setStatus("unknown"); return; }
    setStatus("checking"); setMessage("");
    try {
      const response = await fetch(`${nextConfig.url.replace(/\/$/, "")}/v1/status?printer_id=${encodeURIComponent(printerId)}`, {
        headers: { Authorization: `Bearer ${nextConfig.token}` }, cache: "no-store",
      });
      const body = await response.json() as { worker?: string; enabled?: boolean; error?: string };
      if (!response.ok) throw new Error(body.error ?? `Local helper returned HTTP ${response.status}`);
      setStatus(body.worker === "running" ? "running" : "offline");
      setEnabled(body.enabled ?? null);
      if (body.enabled != null) updateCameraPreviewState(body.enabled);
      setMessage("");
    } catch (error) {
      setStatus("offline"); setEnabled(null);
      setMessage(error instanceof Error ? error.message : "Could not reach the local monitoring helper.");
    }
  }

  async function saveSettings(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = { url: config.url.trim().replace(/\/$/, ""), token: config.token.trim() };
    setConfig(next);
    window.localStorage.setItem("filamentiq-monitor-agent", JSON.stringify(next));
    await requestStatus(next);
  }

  async function setMonitoring(nextEnabled: boolean) {
    setBusy(true); setMessage("");
    try {
      if (nextEnabled) {
        const previewKey = `filamentiq-camera-preview-open:${printerId}`;
        const previewAt = Number(window.localStorage.getItem(previewKey) ?? 0);
        const previewIsOpen = Date.now() - previewAt < 7000;
        if (previewIsOpen) {
          const requestKey = `filamentiq-camera-release-request:${printerId}`;
          const releasedKey = `filamentiq-camera-released:${printerId}`;
          const requestId = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
          window.localStorage.setItem(requestKey, requestId);
          updateCameraPreviewState(true);
          const deadline = Date.now() + 8000;
          while (Date.now() < deadline && window.localStorage.getItem(releasedKey) !== requestId) {
            await new Promise(resolve => window.setTimeout(resolve, 50));
          }
          window.localStorage.removeItem(requestKey);
          if (window.localStorage.getItem(releasedKey) !== requestId) {
            updateCameraPreviewState(false);
            throw new Error("Overview did not release the camera stream. Close the Overview tab and try again.");
          }
        } else {
          updateCameraPreviewState(true);
        }
      }
      const response = await fetch(`${config.url.replace(/\/$/, "")}/v1/monitoring`, {
        method: "POST", headers: { Authorization: `Bearer ${config.token}`, "Content-Type": "application/json" },
        body: JSON.stringify({ printer_id: printerId, enabled: nextEnabled }),
      });
      const body = await response.json() as { enabled?: boolean; error?: string };
      if (!response.ok) throw new Error(body.error ?? `Local helper returned HTTP ${response.status}`);
      setEnabled(body.enabled ?? nextEnabled);
      updateCameraPreviewState(body.enabled ?? nextEnabled);
      setStatus("running");
      setMessage(nextEnabled ? "Monitoring started for this printer." : "Monitoring paused for this printer.");
    } catch (error) {
      if (nextEnabled) updateCameraPreviewState(false);
      if (!(error instanceof Error && error.message.startsWith("Overview did not release"))) setStatus("offline");
      setMessage(error instanceof Error ? error.message : "Could not reach the local monitoring helper.");
    } finally { setBusy(false); }
  }

  const badge = status === "running" ? "Helper connected" : status === "checking" ? "Connecting…" : status === "offline" ? "Helper unavailable" : "Not connected";
  return <section className={card}>
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div><p className="font-mono text-xs uppercase tracking-[.18em] text-slate-400">Monitoring control</p><h2 className="mt-2 text-xl font-semibold">{printerName}</h2><p className="mt-1 max-w-2xl text-sm text-slate-400">The local helper captures camera frames and printer telemetry, then syncs results to this page. Keep that helper running on a computer connected to the printer&apos;s network.</p></div>
      <span className={`rounded-full px-3 py-1 font-mono text-xs ${status === "running" ? "bg-emerald-400/10 text-emerald-300" : "bg-amber-400/10 text-amber-300"}`}>{badge}{status === "running" && enabled != null ? ` · ${enabled ? "Monitoring" : "Paused"}` : ""}</span>
    </div>
    <form onSubmit={saveSettings} className="mt-5 grid gap-3 md:grid-cols-[minmax(220px,1fr)_minmax(220px,1fr)_auto]">
      <label className="text-xs text-slate-400">Local helper address<input value={config.url} onChange={event => setConfig(value => ({ ...value, url: event.target.value }))} className="mt-1 block w-full rounded-lg border border-white/10 bg-[#171c21] px-3 py-2.5 text-sm text-white" placeholder="http://127.0.0.1:8765" /></label>
      <label className="text-xs text-slate-400">Control token<input type="password" value={config.token} onChange={event => setConfig(value => ({ ...value, token: event.target.value }))} className="mt-1 block w-full rounded-lg border border-white/10 bg-[#171c21] px-3 py-2.5 text-sm text-white" placeholder="MONITOR_CONTROL_TOKEN" autoComplete="off" /></label>
      <button type="submit" className="self-end rounded-lg border border-white/10 px-4 py-2.5 text-sm font-medium text-slate-200 hover:bg-white/[.05]">Connect helper</button>
    </form>
    <div className="mt-4 flex flex-wrap gap-2">
      <button type="button" disabled={busy || status !== "running" || enabled === true} onClick={() => void setMonitoring(true)} className="rounded-lg bg-brand-500 px-4 py-2.5 text-sm font-semibold text-white hover:bg-brand-600 disabled:cursor-not-allowed disabled:opacity-40">{busy ? "Working…" : "Start monitoring"}</button>
      <button type="button" disabled={busy || status !== "running" || enabled === false} onClick={() => void setMonitoring(false)} className="rounded-lg border border-white/10 px-4 py-2.5 text-sm font-medium text-slate-200 hover:bg-white/[.05] disabled:cursor-not-allowed disabled:opacity-40">Pause monitoring</button>
    </div>
    {message && <p role="status" className="mt-3 break-words text-sm text-slate-300">{message}</p>}
    <p className="mt-3 text-xs leading-5 text-slate-500">The Overview tab&apos;s preview only displays the camera stream. This control starts or pauses saved snapshots, telemetry, and scheduled Gemini checks. The helper must already be running; a webpage cannot launch a program on your computer.</p>
  </section>;
}
