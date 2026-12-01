import assert from "node:assert/strict";
import test from "node:test";
import { GET, HEAD } from "../src/app/api/adaptive/telemetry/route.ts";
import { displayPercent, selectLifecycle } from "../src/lib/adaptive-telemetry.ts";

const mockPayload = { execution_mode: "paper", data_mode: "mock", positions: [], closed_trades: [] };

const first = { lifecycle_id: "first", opened_at: "2026-11-30T12:01:00Z" };
const second = { lifecycle_id: "second", opened_at: "2026-11-30T12:02:00Z" };

test("selection survives refresh and reorder, with a deterministic fallback on close", () => {
  assert.equal(selectLifecycle([second, first], null), "first");
  assert.equal(selectLifecycle([first, second], "second"), "second");
  assert.equal(selectLifecycle([{ ...second }, { ...first }], "second"), "second");
  assert.equal(selectLifecycle([first], "second"), "first");
  assert.equal(selectLifecycle([], "first"), null);
});

test("display preserves known zero and percent units", () => {
  assert.equal(displayPercent(0), "0.00%");
  assert.equal(displayPercent(12.5), "+12.50%");
  assert.equal(displayPercent(-4.5), "-4.50%");
  assert.equal(displayPercent(null), "Unknown");
});

test("proxy requests only the fixed read-only upstream", async (t) => {
  t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "http://127.0.0.1:8002/api/adaptive/telemetry");
    assert.equal(options.method, "GET");
    assert.equal(options.redirect, "error");
    assert.equal(options.cache, "no-store");
    return Response.json(mockPayload);
  });
  const response = await GET(new Request("http://local/api/adaptive/telemetry?path=/api/admin"));
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.deepEqual(await response.json(), mockPayload);
  assert.equal(HEAD().status, 405);
  assert.equal(fetch.mock.callCount(), 1);
});

test("proxy uses the configured Vercel origin and never forwards request credentials", async (t) => {
  const name = "NEXT_PUBLIC_SOLANA_AGENT_URL";
  const original = process.env[name];
  t.after(() => {
    if (original === undefined) delete process.env[name];
    else process.env[name] = original;
  });
  process.env[name] = "https://telemetry.example.test/";
  t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "https://telemetry.example.test/api/adaptive/telemetry");
    assert.equal(options.headers, undefined);
    return Response.json(mockPayload);
  });
  const request = new Request("https://dashboard.example.test/api/adaptive/telemetry", {
    headers: { Authorization: "Bearer test-value" },
  });
  assert.equal((await GET(request)).status, 200);

  process.env[name] = "https://secret@telemetry.example.test/";
  const rejected = await GET(request);
  assert.equal(rejected.status, 503);
  assert.equal(fetch.mock.callCount(), 1);
  assert.deepEqual(await rejected.json(), { detail: "Adaptive paper telemetry unavailable" });
});

test("proxy hides upstream errors and supports unavailable status", async (t) => {
  const mock = t.mock.method(globalThis, "fetch", async () => {
    throw new Error("private failure");
  });
  for (const result of [undefined, () => new Response("private error", { status: 401 }),
    () => new Response("invalid JSON")]) {
    if (result) mock.mock.mockImplementation(result);
    const response = await GET();
    assert.equal(response.status, 503);
    assert.deepEqual(await response.json(), { detail: "Adaptive paper telemetry unavailable" });
  }
});


test("proxy rejects mismatched provenance and preserves typed offline evidence mode", async (t) => {
  const payload = {
    ...mockPayload, data_mode: "offline_contract_fixture",
    candidate_session: { provenance: "offline_real_contract_fixture", real_provider_status: "ACTIVATION_DISABLED" },
  };
  const mock = t.mock.method(globalThis, "fetch", async () => Response.json(payload));
  const valid = await GET();
  assert.equal(valid.status, 200);
  assert.deepEqual(await valid.json(), payload);
  mock.mock.mockImplementation(async () => Response.json({ ...payload, data_mode: "actual_market_paper" }));
  const incompatible = await GET();
  assert.equal(incompatible.status, 503);
  assert.equal(incompatible.headers.get("Cache-Control"), "no-store");
});
