// Page-view counter kept in the same Upstash Redis as the push subscriptions.
// POST {vid}: count one view (the page sends at most one per browser session). GET: return the stats.
import { hasStore, redis } from "./_store.js";

const bkkDate = (offsetDays = 0) => new Date(Date.now() + 7 * 3600e3 - offsetDays * 864e5).toISOString().slice(0, 10);
const readBody = req => typeof req.body === "string" ? JSON.parse(req.body || "{}") : (req.body || {});

async function stats(days = 30) {
  const dates = Array.from({ length: days }, (_, i) => bkkDate(days - 1 - i));
  const [total, uniq, perDay] = await Promise.all([
    redis("GET", "tandi:views:total"),
    redis("PFCOUNT", "tandi:uv:all"),
    redis("MGET", ...dates.map(d => "tandi:views:" + d))
  ]);
  const uvToday = await redis("PFCOUNT", "tandi:uv:" + dates[dates.length - 1]);
  const series = dates.map((d, i) => ({ date: d, views: Number(perDay[i] || 0) }));
  return {
    total: Number(total || 0),
    visitors: Number(uniq || 0),
    today: series[series.length - 1].views,
    visitorsToday: Number(uvToday || 0),
    last7: series.slice(-7).reduce((a, x) => a + x.views, 0),
    last30: series.reduce((a, x) => a + x.views, 0),
    series
  };
}

export default async function handler(req, res) {
  if (!hasStore()) return res.status(503).json({ error: "store_not_connected" });
  res.setHeader("Cache-Control", "no-store");
  try {
    if (req.method === "POST") {
      const { vid } = readBody(req);
      const day = bkkDate();
      await redis("INCR", "tandi:views:total");
      await redis("INCR", "tandi:views:" + day);
      await redis("EXPIRE", "tandi:views:" + day, 60 * 60 * 24 * 400);
      if (typeof vid === "string" && /^[a-z0-9-]{8,64}$/i.test(vid)) {
        await redis("PFADD", "tandi:uv:all", vid);
        await redis("PFADD", "tandi:uv:" + day, vid);
        await redis("EXPIRE", "tandi:uv:" + day, 60 * 60 * 24 * 400);
      }
    } else if (req.method !== "GET") return res.status(405).end();
    res.status(200).json(await stats());
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
}
