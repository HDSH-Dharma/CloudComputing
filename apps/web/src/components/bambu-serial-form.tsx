"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { TABLES } from "@filamentiq/shared";
import { createClient } from "@/lib/supabase/client";
import { inputClass } from "./ui";

export function BambuSerialForm({ printerId, currentSerial }: { printerId: string; currentSerial: string | null }) {
  const router = useRouter();
  const [serial, setSerial] = useState(currentSerial ?? "");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const normalized = serial.trim();
    if (!normalized || normalized.length > 32) {
      setMessage("Enter the printer serial number (up to 32 characters).");
      return;
    }
    setBusy(true);
    setMessage("");
    const { error } = await createClient().from(TABLES.printers).update({ serial_number: normalized }).eq("id", printerId);
    setBusy(false);
    if (error) {
      setMessage(error.message);
      return;
    }
    setMessage("Serial number saved.");
    router.refresh();
  }

  return <form onSubmit={save} className="mt-4 space-y-2 border-t border-white/[.07] pt-4">
    <label htmlFor={`bambu-serial-${printerId}`} className="block text-xs font-medium text-slate-300">Bambu serial number</label>
    <div className="flex flex-wrap gap-2">
      <input id={`bambu-serial-${printerId}`} value={serial} onChange={(event) => setSerial(event.target.value)} className={`${inputClass} min-w-0 flex-1`} placeholder="Printer serial number" />
      <button type="submit" disabled={busy} className="rounded-lg bg-brand-500 px-3 py-2 text-xs font-semibold text-white hover:bg-brand-600 disabled:opacity-50">{busy ? "Saving..." : "Save serial"}</button>
    </div>
    {message && <p role="status" className="text-xs text-slate-300">{message}</p>}
  </form>;
}
