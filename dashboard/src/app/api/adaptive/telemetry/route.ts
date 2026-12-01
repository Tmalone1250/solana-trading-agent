import { hasAdaptiveProvenance } from "../../../../lib/adaptive-provenance.mjs";

const UPSTREAM = "http://127.0.0.1:8002/api/adaptive/telemetry";
const HEADERS = { "Cache-Control": "no-store" };

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const upstream = await fetch(UPSTREAM, {
      method: "GET",
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(2000),
    });
    if (upstream.ok) {
      const payload: unknown = await upstream.json();
      if (hasAdaptiveProvenance(payload)) {
        return Response.json(payload, { headers: HEADERS });
      }
    }
  } catch {
    // Transport and decoding failures have the same public response.
  }
  return Response.json(
    { detail: "Adaptive paper telemetry unavailable" },
    { headers: HEADERS, status: 503 },
  );
}

export function HEAD() {
  return new Response(null, { status: 405, headers: { Allow: "GET" } });
}
