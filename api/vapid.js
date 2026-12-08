import { hasStore, vapid } from "./_store.js";

export default async function handler(req, res) {
  if (!hasStore()) return res.status(503).json({ error: "store_not_connected" });
  try {
    const { publicKey } = await vapid();
    res.setHeader("Cache-Control", "no-store");
    res.status(200).json({ publicKey });
  } catch (e) {
    res.status(500).json({ error: e.message });
  }
}
