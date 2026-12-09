// Runs from Vercel Cron (see vercel.json) after each update run (07:00 and 16:00 Bangkok). Sends one push per subscriber when data.json has a new "updated" date + "updated_time".
import { redis, vapid, sendTo } from "./_store.js";

export default async function handler(req, res) {
  const secret = process.env.CRON_SECRET;
  if (secret && req.headers.authorization !== `Bearer ${secret}`) return res.status(401).json({ error: "unauthorized" });
  try {
    const host = process.env.VERCEL_PROJECT_PRODUCTION_URL || req.headers.host;
    const base = process.env.DATA_BASE_URL || `https://${host}`;
    const d = await (await fetch(`${base}/data.json?t=${Date.now()}`)).json();
    const last = await redis("GET", "tandi:last_notified");
    const ut = d.updated_time || "07:00";
    const stamp = `${d.updated} ${ut}`;
    // Older values were stored as a bare date, which means the 07:00 run.
    if (!d.updated || stamp === last || (ut === "07:00" && d.updated === last)) return res.status(200).json({ sent: 0, reason: "no_new_update", updated: stamp });

    const fresh = (d.items || []).filter(i => i.added === d.updated && (i.added_time || "07:00") === ut).sort((a, b) => (b.date || "").localeCompare(a.date || ""));
    await redis("SET", "tandi:last_notified", stamp);
    if (!fresh.length) return res.status(200).json({ sent: 0, reason: "no_new_items" });

    const top = fresh[0];
    const payloads = {
      th: { title: `T&I Dispatch · ข่าวใหม่ ${fresh.length} เรื่อง`, body: top.key || top.title, url: "./", tag: "tandi-daily" },
      en: { title: `T&I Dispatch · ${fresh.length} new item${fresh.length > 1 ? "s" : ""}`, body: top.key_en || top.title_en || top.key, url: "./", tag: "tandi-daily" }
    };
    const raw = (await redis("HGETALL", "tandi:subs")) || [];
    const { webpush } = await vapid();
    let sent = 0, removed = 0, failed = 0;
    for (let i = 0; i < raw.length; i += 2) {
      let rec; try { rec = JSON.parse(raw[i + 1]); } catch (_) { continue; }
      const r = await sendTo(webpush, rec.sub, payloads[rec.lang] || payloads.th);
      if (r === "ok") sent++;
      else if (r === "gone") { removed++; await redis("HDEL", "tandi:subs", raw[i]); }
      else failed++;
    }
    res.status(200).json({ sent, removed, failed, items: fresh.length, updated: stamp });
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
}
