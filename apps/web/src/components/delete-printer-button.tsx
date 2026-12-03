"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { TABLES } from "@filamentiq/shared";
import { createClient } from "@/lib/supabase/client";

export function DeletePrinterButton({ printerId, printerName }: { printerId: string; printerName: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function remove() {
    const confirmed = window.confirm(
      `Delete ${printerName}? Its camera settings, credentials, telemetry, snapshots, and monitoring events will be deleted. Print jobs will be kept without a printer link. This cannot be undone.`,
    );
    if (!confirmed) return;

    setBusy(true);
    setError("");
    try {
      const { error: deleteError } = await createClient().from(TABLES.printers).delete().eq("id", printerId);
      if (deleteError) {
        setError(deleteError.message);
        return;
      }
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not delete printer.");
    } finally {
      setBusy(false);
    }
  }

  return <div className="flex flex-col items-end gap-1">
    <button type="button" onClick={remove} disabled={busy} className="rounded-lg border border-red-300/20 px-3 py-1.5 text-xs font-medium text-red-300 hover:bg-red-400/10 disabled:opacity-50">
      {busy ? "Deleting…" : "Delete printer"}
    </button>
    {error && <p role="alert" className="max-w-48 text-right text-xs text-red-300">{error}</p>}
  </div>;
}
