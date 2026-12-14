// Artfolio Feed tick from Cloudflare (always on; the production Mac may be off).
//
// GitHub drops most scheduled runs of the Feed and daily-report workflows, so this Worker
// sends the same repository_dispatch events as scripts/feed_tick.py on the Mac:
//
// - "feed-tick" every hour (four six_hourly_utc17 windows a day, owner decision 2026-12-14).
// - "daily-report-tick" at 05:35 UTC.
//
// Each workflow checks a tick exactly like its schedule run (schedule flag, permit, cadence
// window, run identity; the report skips a day already posted), so a tick from here, a tick
// from the Mac and a cron run on the same day cannot publish or report twice. The cron
// triggers in wrangler.toml decide when this runs; due_events() keeps the hour check so a
// misconfigured trigger never sends a tick outside the window.
//
// Secret GITHUB_TOKEN: fine-grained token limited to the Feed repository with
// "Contents: Read and write" (required by POST /repos/{owner}/{repo}/dispatches).

export const FEED_EVENT = "feed-tick";
export const REPORT_EVENT = "daily-report-tick";
// client_payload.source names this Worker in the run title (instagram_bot.yml run-name), so the
// daily report can tell whether Cloudflare ticks arrive (scripts/report_feed_daily.py).
export const SOURCE = "cloudflare-worker";

// UTC hours, same as TICK_HOURS_UTC in scripts/feed_tick.py (tests/test_feed_tick_worker.py
// checks that both and the wrangler.toml crons agree).
export const TICK_HOURS_UTC = {
  [FEED_EVENT]: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23],
  [REPORT_EVENT]: [5],
};

export function dueEvents(scheduledTime) {
  const hour = new Date(scheduledTime).getUTCHours();
  return Object.entries(TICK_HOURS_UTC)
    .filter(([, hours]) => hours.includes(hour))
    .map(([event]) => event);
}

export async function sendTick(eventType, env, fetchImpl = fetch) {
  const repo = env.GITHUB_REPOSITORY;
  if (!repo) return { sent: false, error: "GITHUB_REPOSITORY_missing" };
  if (!env.GITHUB_TOKEN) return { sent: false, error: "GITHUB_TOKEN_missing" };
  let response;
  try {
    response = await fetchImpl(`https://api.github.com/repos/${repo}/dispatches`, {
      method: "POST",
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        "Content-Type": "application/json",
        "User-Agent": "artfolio-feed-tick-worker",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify({ event_type: eventType, client_payload: { source: SOURCE } }),
    });
  } catch (err) {
    return { sent: false, error: `network: ${String(err).slice(0, 200)}` };
  }
  if (response.status === 204) return { sent: true };
  // GitHub error bodies carry a message and a docs URL, never the token.
  const body = (await response.text().catch(() => "")).slice(0, 300);
  return { sent: false, error: `HTTP ${response.status}: ${body}` };
}

export async function tick(scheduledTime, env, fetchImpl = fetch) {
  const at = new Date(scheduledTime).toISOString().replace(/\.\d{3}Z$/, "Z");
  const events = dueEvents(scheduledTime);
  if (events.length === 0) return [{ at, sent: false, skipped: "outside_window" }];
  const records = [];
  for (const event of events) {
    records.push({ at, event_type: event, ...(await sendTick(event, env, fetchImpl)) });
  }
  return records;
}

export default {
  async scheduled(controller, env, ctx) {
    const records = await tick(controller.scheduledTime, env);
    for (const record of records) console.log(JSON.stringify(record));
    const failed = records.filter((r) => r.error);
    // Throwing marks the cron run as failed in the Cloudflare dashboard (Cron Events).
    if (failed.length) throw new Error(`feed tick failed: ${failed.map((r) => r.error).join("; ")}`);
  },
};
