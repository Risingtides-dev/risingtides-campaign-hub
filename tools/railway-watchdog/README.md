# railway-watchdog

Brings stopped Railway services back on its own.

On 2026-10-06 at 7:43 AM ET, Railway stopped **every** service in the risingtides-dev workspace
at once (24 services across 10 projects, including Campaign Hub and Content Lab). Railway had
no incident that day, so the stop came from the account itself (most likely the workspace's
$100 hard spending cap, or billing). Nothing restarted them, so the sites stayed down for hours.

This is a tiny Cloudflare Worker (Rust, workers-rs). It runs **outside** Railway on purpose:
anything inside Railway is stopped along with everything else.

## Pagination guard

Railway's project listing is paginated (25 per page). The watchdog fetches up to eight pages
per tick. A view is **truncated** when:

- the project page budget (8 pages × 25) is exhausted and there are more pages, or
- any project's `environments` list or any environment's `serviceInstances` list signals a
  next page (meaning services may be missing from the response).

When the view is truncated, or when no services are returned at all:

- **No recovery actions are taken.** Try counts and health-fail streaks are left untouched.
- **Any open incident stays open.** Declaring "all clear" on a partial picture would mask
  an ongoing problem.
- After **three consecutive** truncated or empty views the watchdog posts one alert and
  stops re-alerting until a complete view is seen.

An **absent environment** (one the watchdog is configured to watch but Railway no longer
lists) is different: it is logged but does not block recovery in environments that are
visible and fully enumerated.

## What it does, every minute

1. Asks Railway (up to eight paginated calls) for the state of every service in the
   watched environments.
2. Checks the health URLs it was given (Campaign Hub: `/health`).
3. If something is down:
   - **Spending cap first.** Recovery requires Railway to explicitly report no cap or a cap
     the workspace is under. A confirmed cap breach blocks recovery and opens one alert
     with the available numbers (used $X of a $Y limit). Failed or incomplete billing reads
     (including a missing cap field) also block recovery without spending any retry attempts.
     The watchdog queues one
     alert at the third consecutive recovery check with unreadable billing. A readable
     result or a check that needs no recovery resets the streak. A clear reading lets
     recovery resume within the usual retry limits.
   - **Databases first.** Code services wait until the databases (image-based services such
     as Postgres) in their environment are up.
   - **First try: restore.** It reuses the built image (no rebuild) of the newest deployment that ran
     (`REMOVED`, `CRASHED`, `SUCCESS` or `SLEEPING`). It compares `createdAt` in UTC,
     including fractional seconds, and skips failed builds. Short histories can arrive in
     any order. A full 20-row page must arrive newest first because it may omit deployments.
     If the newest eligible deployment is uncertain, including when timestamps are unusable
     or tied for newest, or if the previous-image redeploy fails, it builds the latest code.
   - **Next tries: fresh build** of the service's latest code.
   - **A running service that fails its health check 3 times in a row** is restarted.
4. Limits so it can never loop or run up a bill: 10 minutes between tries on one service,
   3 tries per service in 2 hours (then it pages a person and stops), and at most 10 actions
   a minute and 40 an hour across everything.
5. If it cannot read Railway's inventory (bad `WORKSPACE_ID`, invalid `WATCH`, or a failed
   API call) for **5 ticks in a row**, it opens an alert saying so. The streak resets on the
   next successful read; no duplicate alert is sent on ticks 6, 7, etc. A missing
   `RAILWAY_TOKEN` (unarmed Worker) is treated as a configuration choice, not a failure —
   the streak is preserved unchanged until the token is set.
6. Alerts: one GitHub issue per incident in `ecfromthedc/fleet-alerts` (the repo Instinct
   watches to text Eric), updated as it works, then closed with "Everything is running again"
   and how long it took. Without `GITHUB_TOKEN`, alerts are only written to the Worker log.

It never deletes, scales, or changes settings. The only Railway calls that change anything
are: redeploy a past deployment, deploy a service, restart a deployment.

## What it watches

The `WATCH` var in `wrangler.toml`: every production environment that was running on
2026-10-06. Per environment you can add `health` (service name -> URL) and `skip` (service
names never to touch). A new project is not watched until you add its environment id.

## Install

```sh
cd tools/railway-watchdog
wrangler kv namespace create WATCHDOG          # put the printed id into wrangler.toml
wrangler deploy
wrangler secret put RAILWAY_TOKEN              # see below
wrangler secret put GITHUB_TOKEN               # optional: the token fleet-deadman uses for fleet-alerts
```

`RAILWAY_TOKEN` must be a **workspace token** for risingtides-dev or a workspace member's
account token (Railway: Account settings, Tokens). It must be able to list watched services,
read the workspace's billing status, and perform recovery mutations. If billing is unreadable,
recovery stays on hold and alerts after three consecutive recovery checks. A project token
cannot see other projects. Verify billing access with the chosen token before enablement. Keep the
watchdog off until authorized. Eric must approve the source merge and resulting Campaign Hub
redeployment. Token provisioning, watchdog deployment, and enablement each require separate
authorization.

## Pause it (planned maintenance)

If you stop a service on purpose, the watchdog will bring it back. Pause it first:

```sh
wrangler kv key put paused 1 --binding WATCHDOG --remote      # pause
wrangler kv key delete paused --binding WATCHDOG --remote     # resume
```

Any value that is not blank pauses it. A missing key, or a value of only spaces, does not.
If the watchdog cannot read the `paused` key at all, it pauses itself for that minute (fail
closed), so a KV outage cannot turn recovery on during maintenance.

A paused tick only reads Railway's inventory. It runs no health checks or billing calls and
takes no recovery action, and it keeps saved tries, health counters, restore state and the
inventory and billing failure streaks as they were. A failed inventory read changes nothing.
An open incident is closed (the usual "running again" note) only when the inventory shows every watched
service up; a missing watched environment is not enough evidence. Alerts already queued still
go out. Checks resume on their own once the key reads as missing or blank.

Or add the service to `skip` in `WATCH` for good.

## When Railway cannot be read

If the Railway inventory cannot be read (network error, bad token, API error), or `WORKSPACE_ID`
or `WATCH` is invalid, that minute does nothing on Railway: no restarts, no deploys, and an open
incident is never closed (an unreadable Railway proves nothing about recovery). The saved tries
and health counters are kept. The worker counts one failure per tick in `state.read_fail_streak`.
The fifth consecutive failure queues one alert on the open incident, or opens an incident if
needed. Further failures in that streak queue no additional alert. The first successful inventory
read resets the streak before normal recovery evaluation. Without `RAILWAY_TOKEN`, the watchdog
stays unarmed and skips configuration validation, preserving the saved streak and continuing to
deliver queued alerts.

## State and tick lease

The single `WatchdogBrain` Durable Object (`BRAIN`) owns attempts, health and read counters,
incidents, and the alert outbox. A tick acquires a 90-second lease before reading or checking.
Only the current owner can commit a decision or save delivery results and release the lease.
Denied ownership, unreadable saved state, or a failed decision commit ends the tick before
external actions or alert delivery.

Attempts are saved before any Railway mutation and survive lease expiry. If a tick stops
after committing, those attempts still count toward cooldowns and limits. No new Railway
action or alert request starts after 40 seconds. Undelivered alerts stay in the outbox.

KV holds the `paused` switch and a best-effort, read-only mirror at `state`. The Durable
Object starts with empty state on first use. Editing the KV mirror cannot seed or reset it.

```sh
wrangler tail railway-watchdog
wrangler kv key get state --binding WATCHDOG --remote         # tries, incident, outbox, read_fail_streak, billing_failures
```

## Layout and tests

- `src/core.rs`: pure decisions and lease checks. `src/lib.rs`: Worker and Durable Object glue.
- `cargo test`: unit tests, including a replay of the 2026-10-06 outage.
- `bash tests/smoke.sh`: end-to-end against `wrangler dev` and `tests/mock.mjs` (a fake Railway,
  health URL and GitHub). Fake secrets only. Needs wrangler, node, jq, worker-build. ~4 min.
  Covers pause, blank pause value and resume (a stopped service with an unused attempt budget), closing an incident while paused, and a streak of
  failed Railway inventory or billing reads. Two overlapping ticks against a delayed Railway
  inventory check share one attempt. Invalid watch configuration leaves an unarmed worker's
  saved state intact and sends no new alerts.
- Run `SNAPSHOT=file.json WATCH="..." cargo test dry_run -- --ignored --nocapture` to replay a
  saved Railway inventory snapshot. The replay uses a clear billing fixture and makes no API calls.
