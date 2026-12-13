import assert from "node:assert/strict";
import { test } from "node:test";

import worker, { dueEvents, sendTick, tick } from "../src/index.js";

const ENV = { GITHUB_REPOSITORY: "owner/repo", GITHUB_TOKEN: "test-token" };
const at = (h, m = 35) => Date.UTC(2026, 11, 12, h, m);

function fakeFetch(status = 204, body = "") {
  const calls = [];
  const impl = async (url, init) => {
    calls.push({ url, init });
    return new Response(status === 204 ? null : body, { status });
  };
  return { calls, impl };
}

test("feed tick only from 17 to 22 UTC, report tick only at 05 UTC, never both", () => {
  for (let h = 0; h < 24; h++) {
    const events = dueEvents(at(h));
    assert.ok(events.length <= 1);
    if (h >= 17 && h <= 22) assert.deepEqual(events, ["feed-tick"]);
    else if (h === 5) assert.deepEqual(events, ["daily-report-tick"]);
    else assert.deepEqual(events, []);
  }
});

test("sendTick posts a repository_dispatch with the token", async () => {
  const { calls, impl } = fakeFetch();
  assert.deepEqual(await sendTick("feed-tick", ENV, impl), { sent: true });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.github.com/repos/owner/repo/dispatches");
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.headers.Authorization, "Bearer test-token");
  assert.ok(calls[0].init.headers["User-Agent"]);
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    event_type: "feed-tick",
    client_payload: { source: "cloudflare-worker" },
  });
});

test("missing secret or repo sends nothing", async () => {
  const { calls, impl } = fakeFetch();
  assert.equal((await sendTick("feed-tick", { GITHUB_REPOSITORY: "o/r" }, impl)).error, "GITHUB_TOKEN_missing");
  assert.equal((await sendTick("feed-tick", { GITHUB_TOKEN: "t" }, impl)).error, "GITHUB_REPOSITORY_missing");
  assert.equal(calls.length, 0);
});

test("HTTP and network failures are reported without the token", async () => {
  const bad = await sendTick("feed-tick", ENV, fakeFetch(401, '{"message":"Bad credentials"}').impl);
  assert.equal(bad.sent, false);
  assert.match(bad.error, /^HTTP 401: .*Bad credentials/);
  const net = await sendTick("feed-tick", ENV, async () => { throw new Error("boom"); });
  assert.equal(net.sent, false);
  assert.match(net.error, /^network: .*boom/);
  assert.ok(!bad.error.includes("test-token") && !net.error.includes("test-token"));
});

test("tick outside the window sends nothing", async () => {
  const { calls, impl } = fakeFetch();
  assert.deepEqual(await tick(at(12), ENV, impl), [{ at: "2026-12-12T12:35:00Z", sent: false, skipped: "outside_window" }]);
  assert.equal(calls.length, 0);
});

test("tick in the window returns one record per event", async () => {
  const { calls, impl } = fakeFetch();
  assert.deepEqual(await tick(at(5), ENV, impl), [{ at: "2026-12-12T05:35:00Z", event_type: "daily-report-tick", sent: true }]);
  assert.equal(calls.length, 1);
});

test("scheduled handler throws on failure so Cloudflare marks the run failed", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = fakeFetch(403, "forbidden").impl;
  const log = console.log;
  console.log = () => {};
  try {
    await assert.rejects(worker.scheduled({ scheduledTime: at(18) }, ENV, {}), /feed tick failed: HTTP 403/);
    globalThis.fetch = fakeFetch().impl;
    await worker.scheduled({ scheduledTime: at(18) }, ENV, {});
    await worker.scheduled({ scheduledTime: at(12) }, ENV, {});
  } finally {
    globalThis.fetch = realFetch;
    console.log = log;
  }
});
