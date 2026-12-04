import { createClient } from "https://esm.sh/@supabase/supabase-js@2.47.10";

const env = (key: string) => Deno.env.get(key);
const SUPABASE_URL = env("SUPABASE_URL") ?? "";
const SERVICE_ROLE_KEY = env("SUPABASE_SERVICE_ROLE_KEY") ?? "";
const BOT_TOKEN = env("TELEGRAM_BOT_TOKEN") ?? "";
const WEBHOOK_SECRET = env("TELEGRAM_WEBHOOK_SECRET") ?? "";
const db = createClient(SUPABASE_URL, SERVICE_ROLE_KEY, { auth: { persistSession: false } });

async function reply(chatId: number, text: string) {
  const response = await fetch(`https://api.telegram.org/bot${BOT_TOKEN}/sendMessage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: chatId, text }),
  });
  if (!response.ok) throw new Error(`Telegram sendMessage failed: ${response.status}`);
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return new Response("Method not allowed", { status: 405 });
  if (!SUPABASE_URL || !SERVICE_ROLE_KEY || !BOT_TOKEN || !WEBHOOK_SECRET) {
    console.error("Telegram webhook secrets are not configured");
    return new Response("Webhook is not configured", { status: 500 });
  }
  if (req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== WEBHOOK_SECRET) {
    return new Response("Unauthorized", { status: 401 });
  }

  try {
    const update = await req.json();
    const message = update?.message;
    const chatId = message?.chat?.id;
    const text = typeof message?.text === "string" ? message.text.trim() : "";
    if (!Number.isSafeInteger(chatId) || !text.startsWith("/start")) return new Response("ok");

    const token = text.split(/\s+/, 2)[1];
    if (!token || !/^[A-Za-z0-9_-]{6,128}$/.test(token)) {
      await reply(chatId, "To connect FilamentIQ, create a link code in the app's Telegram tab, then send /start YOUR_CODE here.");
      return new Response("ok");
    }

    const { data: ownerId, error } = await db.rpc("consume_telegram_link_token", {
      p_token: token,
      p_chat_id: chatId,
    });
    if (error) throw error;
    // The code is used up now. A 500 here would make Telegram resend the update, and the retry
    // would tell an already linked user "invalid code", so a failed reply is only logged.
    await reply(chatId, ownerId
      ? "FilamentIQ is connected. You'll receive print warnings here. This bot only sends alerts; it never controls or stops your printer."
      : "That FilamentIQ link code is invalid or expired. Create a new code in the app's Telegram tab.")
      .catch((e) => console.error("Telegram reply failed after linking", e));
    return new Response("ok");
  } catch (error) {
    console.error("Telegram webhook failed", error);
    return new Response("Webhook processing failed", { status: 500 });
  }
});
