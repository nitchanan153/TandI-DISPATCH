import { redis, vapid, sendTo } from "./_store.js";

const readBody = req => typeof req.body === "string" ? JSON.parse(req.body || "{}") : (req.body || {});

export default async function handler(req, res) {
  try {
    const body = readBody(req);
    const sub = body.subscription;
    if (!sub || typeof sub.endpoint !== "string" || !/^https:\/\//.test(sub.endpoint)) {
      return res.status(400).json({ error: "bad_subscription" });
    }
    if (req.method === "DELETE") {
      await redis("HDEL", "tandi:subs", sub.endpoint);
      return res.status(200).json({ ok: true });
    }
    if (req.method !== "POST") return res.status(405).end();
    const lang = body.lang === "en" ? "en" : "th";
    await redis("HSET", "tandi:subs", sub.endpoint, JSON.stringify({ sub, lang, at: Date.now() }));
    const { webpush } = await vapid();
    await sendTo(webpush, sub, lang === "en"
      ? { title: "T&I Dispatch", body: "Alerts are on. You will get a notification when new items arrive each morning.", tag: "tandi-welcome" }
      : { title: "T&I Dispatch", body: "เปิดการแจ้งเตือนแล้ว จะแจ้งทุกเช้าเมื่อมีข่าวใหม่", tag: "tandi-welcome" });
    res.status(200).json({ ok: true });
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
}
