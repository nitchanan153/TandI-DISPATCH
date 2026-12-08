// Tiny Upstash Redis REST client. Works with the env vars that Vercel's Upstash/KV integration adds.
import * as webpush from "web-push";

const URL_ = process.env.KV_REST_API_URL || process.env.UPSTASH_REDIS_REST_URL;
const TOKEN = process.env.KV_REST_API_TOKEN || process.env.UPSTASH_REDIS_REST_TOKEN;

export const hasStore = () => Boolean(URL_ && TOKEN);

export async function redis(...cmd) {
  if (!hasStore()) throw new Error("Redis is not connected (KV_REST_API_URL / KV_REST_API_TOKEN missing)");
  const r = await fetch(URL_, {
    method: "POST",
    headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" },
    body: JSON.stringify(cmd)
  });
  const j = await r.json();
  if (j.error) throw new Error(j.error);
  return j.result;
}

// VAPID keys: taken from env if set, otherwise generated once and kept in Redis.
export async function vapid() {
  let pub = process.env.VAPID_PUBLIC_KEY, priv = process.env.VAPID_PRIVATE_KEY;
  if (!pub || !priv) {
    let raw = await redis("GET", "tandi:vapid");
    if (!raw) {
      const k = webpush.generateVAPIDKeys();
      await redis("SET", "tandi:vapid", JSON.stringify(k), "NX");
      raw = await redis("GET", "tandi:vapid");
    }
    ({ publicKey: pub, privateKey: priv } = JSON.parse(raw));
  }
  webpush.setVapidDetails(process.env.VAPID_SUBJECT || "https://github.com/nitchanan153/TandI-DISPATCH", pub, priv);
  return { publicKey: pub, webpush };
}

// Send one push. Returns "ok", "gone" (subscription expired: remove it) or "error".
export async function sendTo(webpushLib, sub, payload) {
  try {
    await webpushLib.sendNotification(sub, JSON.stringify(payload), { TTL: 60 * 60 * 20 });
    return "ok";
  } catch (e) {
    if (e.statusCode === 404 || e.statusCode === 410) return "gone";
    console.error("push failed", e.statusCode, e.body || e.message);
    return "error";
  }
}
