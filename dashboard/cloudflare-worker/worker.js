/* Pump.fun Terminal — dashboard snapshot API (Phase 8).
 *
 * GET  /health          -> {status:"ok", paper_only:true}
 * GET  /api/snapshot    -> latest stored snapshot JSON (from D1 `snapshots`)
 * POST /api/snapshot    -> store a snapshot; requires Authorization:
 *                          Bearer <SYNC_TOKEN> (Worker secret, never in code)
 *
 * Bindings (see wrangler.toml): DB (D1), SYNC_TOKEN (secret),
 * PAGES_ORIGIN (var, CORS allow-list origin for the Pages frontend).
 */

function corsHeaders(env) {
  return {
    "Access-Control-Allow-Origin": env.PAGES_ORIGIN || "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type",
  };
}

function json(body, status, env) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      // Round 4: never let any intermediary cache a snapshot response —
      // a cached copy could be served without these CORS headers or go
      // stale while looking current.
      "Cache-Control": "no-store",
      "Vary": "Origin",
      ...corsHeaders(env),
    },
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(env) });
    }
    if (url.pathname === "/health") {
      return json({ status: "ok", paper_only: true, simulated: true }, 200, env);
    }
    if (url.pathname === "/api/snapshot" && request.method === "GET") {
      if (!env.DB) return json({ error: "D1 not bound" }, 503, env);
      const row = await env.DB.prepare(
        "SELECT snapshot_json, received_at FROM snapshots ORDER BY id DESC LIMIT 1"
      ).first();
      if (!row) {
        return json({
          paper_only: true, simulated: true, system_online: false,
          heartbeat: null, generated_at: null,
          note: "No snapshot received yet — local engine has not synced.",
        }, 200, env);
      }
      const snap = JSON.parse(row.snapshot_json);
      snap.received_at = row.received_at;
      return json(snap, 200, env);
    }
    if (url.pathname === "/api/snapshot" && request.method === "POST") {
      const auth = request.headers.get("Authorization") || "";
      if (!env.SYNC_TOKEN || auth !== `Bearer ${env.SYNC_TOKEN}`) {
        return json({ error: "unauthorized" }, 401, env);
      }
      if (!env.DB) return json({ error: "D1 not bound" }, 503, env);
      let snap;
      try {
        snap = await request.json();
      } catch {
        return json({ error: "invalid JSON" }, 400, env);
      }
      if (!snap || snap.paper_only !== true) {
        return json({ error: "snapshot must be a paper-only dashboard payload" }, 400, env);
      }
      const receivedAt = new Date().toISOString();
      await env.DB.prepare(
        "INSERT INTO snapshots (snapshot_json, generated_at, received_at) VALUES (?1, ?2, ?3)"
      ).bind(JSON.stringify(snap), snap.generated_at || null, receivedAt).run();
      // Keep only the most recent 50 snapshots.
      await env.DB.prepare(
        "DELETE FROM snapshots WHERE id NOT IN (SELECT id FROM snapshots ORDER BY id DESC LIMIT 50)"
      ).run();
      return json({ stored: true, received_at: receivedAt }, 200, env);
    }
    return json({ error: "not found" }, 404, env);
  },
};
