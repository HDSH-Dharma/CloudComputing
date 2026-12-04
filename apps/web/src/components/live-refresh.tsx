"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { TABLES } from "@filamentiq/shared";
import { createClient } from "@/lib/supabase/client";

// Telemetry and snapshots arrive every few seconds; the monitoring page streams those itself.
const OWNED = [TABLES.printers, TABLES.spools, TABLES.spoolWeighins, TABLES.gcodeFiles, TABLES.printJobs,
  TABLES.monitoringEvents, TABLES.aiChatSessions, TABLES.aiChatMessages];

/** Re-renders the current page when any of the user's rows change, so other open tabs stay current. */
export function LiveRefresh({ userId }: { userId: string }) {
  const router = useRouter();
  useEffect(() => {
    const supabase = createClient();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const refresh = () => { clearTimeout(timer); timer = setTimeout(() => router.refresh(), 400); };
    const channel = supabase.channel(`live:${userId}`);
    for (const table of OWNED) channel.on("postgres_changes", { event: "*", schema: "public", table, filter: `owner_id=eq.${userId}` }, refresh);
    channel.on("postgres_changes", { event: "*", schema: "public", table: TABLES.profiles, filter: `id=eq.${userId}` }, refresh);
    // Join with the user's token; joining before it loads subscribes as anon, and RLS then hides every row.
    let gone = false;
    void supabase.realtime.setAuth().then(() => gone || channel.subscribe());
    // Realtime cannot filter DELETE events by owner, so deletes show up when the tab is shown again.
    const onVisible = () => { if (!document.hidden) refresh(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => { gone = true; clearTimeout(timer); document.removeEventListener("visibilitychange", onVisible); void supabase.removeChannel(channel); };
  }, [router, userId]);
  return null;
}
