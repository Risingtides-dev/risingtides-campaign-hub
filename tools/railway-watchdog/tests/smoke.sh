#!/bin/bash
# Local end-to-end test: `wrangler dev` (local KV and Durable Object) + tests/mock.mjs standing in for
# Railway, a health URL and GitHub. FAKE secrets only; no real network call leaves this machine.
# Replays the 2026-10-06 outage and the guard rails. ~2.5 min. Usage: bash tests/smoke.sh
set -u
cd "$(dirname "$0")/.." || exit 1
MOCK_PORT=${MOCK_PORT:-18797}; DEV_PORT=${DEV_PORT:-18798}
W="http://127.0.0.1:$DEV_PORT"; M="http://127.0.0.1:$MOCK_PORT"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/railway-watchdog.XXXXXX") || exit 1
DEV_PID=; MOCK_PID=
trap 'kill $MOCK_PID $DEV_PID 2>/dev/null; wait 2>/dev/null; rm -rf "$TMP"' EXIT
cat > "$TMP/secrets.env" <<S
RAILWAY_TOKEN=fake-railway-token
GITHUB_TOKEN=fake-github-token
S
WATCH="[{\"env\":\"e1\"},{\"env\":\"e2\",\"health\":{\"lab\":\"$M/health/lab\"}},{\"env\":\"e3\"}]"
fails=0
ok()   { echo "PASS $1"; }
bad()  { echo "FAIL $1"; fails=$((fails+1)); }
expect() { [ "$2" = "$3" ] && ok "$1" || bad "$1 (want $3, got $2)"; }
tick() { curl -fsS -o /dev/null "$W/__scheduled?cron=*+*+*+*+*" || exit 1; sleep 1; }
set_() { curl -fsS -o /dev/null -X POST -H 'Content-Type: application/json' -d "$1" "$M/__set" || exit 1; }
L() { curl -fsS "$M/__log"; }
ncalls() { L | jq '.calls|length'; }
calls_since() { L | jq -c --argjson n "$1" '[.calls[$n:][]|[.op,(.id//.service)]]'; }
alert_counts() { L | jq -c '[.issues, .comments] | map(length)'; }
kv_state() { wrangler kv key get state --binding WATCHDOG --local --persist-to "$TMP/state" 2>/dev/null; }

start_dev() {
  env -u RAILWAY_TOKEN wrangler dev --port "$DEV_PORT" --ip 127.0.0.1 --test-scheduled --persist-to "$TMP/state" \
    --env-file "$1" \
    --var "RAILWAY_API:$M/graphql" --var "GITHUB_API_BASE:$M" --var "WORKSPACE_ID:$2" \
    --var "COOLDOWN_S:60" --var "WATCH:$3" \
    > "$TMP/dev.log" 2>&1 & DEV_PID=$!
  for _ in $(seq 1 240); do
    curl -s -o /dev/null "$W/" && return
    kill -0 "$DEV_PID" 2>/dev/null || break
    sleep 1
  done
  echo "wrangler dev did not start"; tail -30 "$TMP/dev.log"; exit 1
}

stop_dev() { kill "$DEV_PID" 2>/dev/null; wait "$DEV_PID" 2>/dev/null; DEV_PID=; }

node tests/mock.mjs "$MOCK_PORT" > "$TMP/mock.log" 2>&1 & MOCK_PID=$!
start_dev "$TMP/secrets.env" abc-123 "$WATCH"

echo "== everything running"
tick
expect "no Railway actions"                 "$(ncalls)" 0
expect "no alert issue"                     "$(L | jq '.issues|length')" 0
expect "token accepted by Railway"          "$(L | jq '.authFails')" 0
expect "no HTTP surface"                    "$(curl -s -o /dev/null -w '%{http_code}' "$W/status")" 404

echo "== the 2026-10-06 outage: Railway removes every deployment in campaign-hub"
set_ '{"services":{"pg":{"latest":null,"active":[]},"app":{"latest":null,"active":[]},"bk":{"latest":null,"active":[]}}}'
n=$(ncalls); tick
expect "database restored first, alone"     "$(calls_since "$n")" '[["redeploy","pg-old"]]'
expect "restore reuses the built image"     "$(L | jq '.calls[-1].previousImage')" true
expect "one alert issue opened"             "$(L | jq '.issues|length')" 1
expect "issue carries the key line"         "$(L | jq -r '.issues[0].body|split("\n")[0]')" "key: RAILWAY-WATCHDOG"
L | jq -r '.issues[0].body' | grep -q '\*\*Postgres\*\* (campaign-hub / production) was not running' \
  && ok "issue text is plain English" || bad "issue text is plain English"

echo "== database still starting: code services wait"
set_ '{"services":{"pg":{"latest":"DEPLOYING","active":[["pg-new","DEPLOYING"]]}}}'
n=$(ncalls); tick
expect "nothing while the database starts"  "$(calls_since "$n")" '[]'

echo "== database up: code services come back; a lost image falls back to a fresh build"
# mock.mjs serves app's deployment history oldest-first (app-older → app-old → f2 → f3);
# the watchdog must sort by createdAt to pick app-old over the older eligible deployment.
set_ '{"services":{"pg":{"latest":"SUCCESS","active":[["pg-new","SUCCESS"]]}},"failIds":["bk-old"]}'
n=$(ncalls); tick
expect "newest app image restored from reversed history, cron falls back" "$(calls_since "$n")" \
  '[["redeploy","app-old"],["redeploy","bk-old"],["deploy","bk"]]'
expect "update posted on the same issue"    "$(L | jq '[.comments[]|select(.issue==1)]|length')" 1

echo "== all running again: issue closes"
set_ '{"services":{"app":{"latest":"SUCCESS","active":[["a2","SUCCESS"]]},"bk":{"latest":"SUCCESS"}}}'
n=$(ncalls); tick
expect "no more actions"                    "$(calls_since "$n")" '[]'
expect "issue closed"                       "$(L | jq -r '.issues[0].state')" closed
L | jq -r '.comments[-1].body' | grep -q '^Everything is running again' && ok "resolved text" || bad "resolved text"
n=$(ncalls); tick
expect "quiet afterwards"                   "$(calls_since "$n")" '[]'
expect "no extra comments"                  "$(L | jq '.comments|length')" 2

echo "== a running service fails its health check 3 times: restart"
set_ '{"health":{"lab":500}}'
n=$(ncalls); tick; tick
expect "no restart on a short blip"         "$(calls_since "$n")" '[]'
expect "a short blip pages nobody"          "$(L | jq '.issues|length')" 1
tick
expect "restarted the running deployment"   "$(calls_since "$n")" '[["restart","lab-live"]]'
expect "new alert issue"                    "$(L | jq '.issues|length')" 2
set_ '{"health":{"lab":200}}'; tick
expect "health back: issue closed"          "$(L | jq -r '.issues[1].state')" closed

echo "== spending cap: never restart, page once with the numbers"
set_ '{"services":{"lab":{"latest":null,"active":[]}},"billing":{"over":true,"usage":123.45,"hard":100}}'
n=$(ncalls); tick; tick
expect "no actions while capped"            "$(calls_since "$n")" '[]'
expect "one cap issue"                      "$(L | jq '.issues|length')" 3
L | jq -r '.issues[2].body' | grep -q 'used \$123.45 of a \$100.00 hard limit' && ok "cap numbers in the alert" || bad "cap numbers in the alert"
echo "waiting 60 s for the lab's restart cooldown..."; sleep 60
set_ "$(jq -nc '{billing: {over: false, usage: 20, hard: 200}, services: {lab: {deployments:
  ([["lab-old", "REMOVED", "2026-10-06T12:00:00Z"]] +
  [range(19) | ["failed-\(.)", "FAILED", "2026-10-06T11:00:00Z"]])}}}')"
n=$(ncalls); tick
expect "cap lifted: full reversed history falls back to a fresh build" "$(calls_since "$n")" \
  '[["deploy","lab"]]'

echo "== lab recovered: close the cap incident before the pause checks"
set_ '{"services":{"lab":{"latest":"SUCCESS","active":[["lab-live","SUCCESS"]]}}}'
tick
expect "cap issue closed"                   "$(L | jq -r '.issues[2].state')" closed

echo "== paused: a stopped service with an unused attempt budget is left alone, then revived on resume"
wrangler kv key put paused 1 --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1
set_ '{"services":{"wk":{"latest":null,"active":[]}}}'
n=$(ncalls); tick
expect "no actions while paused"            "$(calls_since "$n")" '[]'
wrangler kv key put paused "   " --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1
n=$(ncalls); tick
expect "a blank pause value does not pause" "$(calls_since "$n")" '[["redeploy","wk-old"]]'
set_ '{"services":{"wk":{"latest":null,"active":[]}}}'
wrangler kv key put paused 1 --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1
n=$(ncalls); tick
expect "paused again: still no actions"     "$(calls_since "$n")" '[]'
wrangler kv key delete paused --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1
echo "waiting 60 s for the wk restart cooldown..."; sleep 60
n=$(ncalls); tick
expect "resumed: second try on the service" "$(calls_since "$n")" '[["deploy","wk"]]'
expect "pause kept the saved attempts"      "$(wrangler kv key get state --binding WATCHDOG --local --persist-to "$TMP/state" 2>/dev/null | jq '.tries["e2/wk"]|length')" 2

echo "== Railway cannot be read five ticks in a row: no mutation, no false recovery, one alert"
wrangler kv key delete paused --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1 || exit 1
set_ '{"failRailway":false,"health":{"lab":200},"services":{
  "pg":{"latest":"SUCCESS","active":[["pg-live","SUCCESS"]]},
  "app":{"latest":"SUCCESS","active":[["app-live","SUCCESS"]]},
  "bk":{"latest":"SUCCESS","active":[]},
  "wk":{"latest":"SUCCESS","active":[["wk-live","SUCCESS"]]},
  "lab":{"latest":"SUCCESS","active":[["lab-live","SUCCESS"]]},
  "race":{"latest":"SUCCESS","active":[["race-live","SUCCESS"]]}}}'
n=$(ncalls); tick
expect "healthy starting inventory needs no mutations" "$(calls_since "$n")" '[]'
expect "no open issue before the streak"   "$(L | jq '[.issues[] | select(.state == "open")] | length')" 0
issues=$(L | jq '.issues|length'); c=$(L | jq '.comments|length')
set_ '{"failRailway":true}'
tick; tick; tick; tick
expect "no alert after four failures"      "$(alert_counts)" "[$issues,$c]"
expect "four failures counted"             "$(kv_state | jq '.read_fail_streak')" 4
tick
expect "one alert at the fifth failure"    "$(alert_counts)" "[$((issues + 1)),$c]"
expect "five failures counted"             "$(kv_state | jq '.read_fail_streak')" 5
L | jq -r '.issues[-1].body' | grep -q 'could not read Railway.*5' && ok "read-failure text" || bad "read-failure text"
tick
expect "no duplicate issue or comment at six" "$(alert_counts)" "[$((issues + 1)),$c]"
expect "six failures counted"              "$(kv_state | jq '.read_fail_streak')" 6
expect "incident stays open on failure"    "$(L | jq -r '.issues[-1].state')" open
expect "no Railway mutations on read failure" "$(calls_since "$n")" '[]'

echo "== advertised continuation fails: partial evidence cannot authorize recovery or close"
set_ '{"failRailway":false,"paginate":true,"failContinuation":true}'
before=$(kv_state | jq -cS 'del(.read_fail_streak,.truncated_streak,.incomplete_views)')
reads=$(L | jq -c '[.healthReads,.billingReads,.historyReads]')
tick
expect "continuation failure counted once" "$(kv_state | jq '.read_fail_streak')" 7
expect "failed continuation is truncated" "$(kv_state | jq '.truncated_streak')" 1
expect "saved recovery state preserved" "$(kv_state | jq -cS 'del(.read_fail_streak,.truncated_streak,.incomplete_views)')" "$before"
expect "no health, billing or deployment-history reads" "$(L | jq -c '[.healthReads,.billingReads,.historyReads]')" "$reads"
expect "no recovery on failed continuation" "$(calls_since "$n")" '[]'
expect "failed continuation keeps incident open" "$(L | jq -r '.issues[-1].state')" open
wrangler kv key put paused 1 --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1
saved=$(kv_state | jq -cS .); tick
expect "paused failed continuation preserves all state" "$(kv_state | jq -cS .)" "$saved"
expect "paused continuation skips all other reads" "$(L | jq -c '[.healthReads,.billingReads,.historyReads]')" "$reads"
expect "paused continuation keeps incident open" "$(L | jq -r '.issues[-1].state')" open
wrangler kv key delete paused --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1
set_ '{"failContinuation":false}'
echo "== Railway readable again: normal evaluation resumes"
set_ '{"failRailway":false}'
tick
expect "no actions on a healthy world"      "$(calls_since "$n")" '[]'
expect "two pages fetched with encoded cursor" "$(L | jq -c '[.cursors[-2] == null, .cursors[-1] == "page \"two\"\\cursor\n☃"]')" '[true,true]'
expect "complete continuation resets truncation" "$(kv_state | jq '.truncated_streak')" 0
set_ '{"paginate":false}'
expect "streak reset"                       "$(kv_state | jq '.read_fail_streak')" 0
expect "incident closed after a good read"  "$(L | jq -r '.issues[-1].state')" closed
L | jq -r '.comments[-1].body' | grep -q '^Everything is running again' && ok "resolved after a good read" || bad "resolved after a good read"

echo "== unreadable spending cap: block recovery, alert once at three, then resume on a clear reading"
set_ '{"billingFail":true}'
n=$(ncalls); issues=$(L | jq '.issues|length'); c=$(L | jq '.comments|length')
reads=$(L | jq '.billingReads')
tick
expect "healthy tick skips billing query"  "$(L | jq '.billingReads')" "$reads"
expect "healthy tick opens no alert"       "$(L | jq '.issues|length')" "$issues"
set_ '{"services":{"pg":{"latest":null,"active":[]}}}'
saved_tries=$(wrangler kv key get state --binding WATCHDOG --local --persist-to "$TMP/state" 2>/dev/null | jq -c '.tries')
tick
expect "first billing failure counted"     "$(kv_state | jq '.billing_failures')" 1
set_ '{"billingFail":false,"billing":{"usage":20,"hard":200}}'
tick
expect "incomplete billing counted too"    "$(kv_state | jq '.billing_failures')" 2
expect "no alert before the third failure" "$(L | jq '.issues|length')" "$issues"
tick
expect "third billing failure counted"     "$(kv_state | jq '.billing_failures')" 3
tick
expect "fourth billing failure counted"    "$(kv_state | jq '.billing_failures')" 4
expect "no mutations on billing failure"   "$(calls_since "$n")" '[]'
expect "no tries spent on billing failure" "$(wrangler kv key get state --binding WATCHDOG --local --persist-to "$TMP/state" 2>/dev/null | jq -c '.tries')" "$saved_tries"
expect "one billing issue"                 "$(L | jq '.issues|length')" "$((issues + 1))"
expect "no duplicate billing alert"        "$(L | jq '.comments|length')" "$c"
L | jq -r '.issues[-1].body' | grep -q 'could not verify the Railway spending cap' && ok "billing alert text" || bad "billing alert text"
set_ '{"billingFail":false,"billing":{"over":false,"usage":20,"hard":200}}'
tick
expect "clear billing allows recovery"     "$(calls_since "$n")" '[["deploy","pg"]]'
expect "billing streak reset"              "$(wrangler kv key get state --binding WATCHDOG --local --persist-to "$TMP/state" 2>/dev/null | jq '.billing_failures')" 0

echo "== simultaneous ticks: only the lease owner reads and acts"
set_ '{"services":{"pg":{"latest":"SUCCESS","active":[["pg-live","SUCCESS"]]},"race":{"latest":null,"active":[]}},"inventoryDelayMs":4000}'
reads=$(L | jq '.inventoryReads'); n=$(ncalls)
tick & first=$!
for _ in $(seq 1 30); do
  [ "$(L | jq '.inventoryReads')" -gt "$reads" ] && break
  sleep 0.1
done
expect "first tick is in delayed inventory" "$(L | jq '.inventoryReads')" "$((reads + 1))"
tick
wait "$first" || exit 1
expect "overlap denied before inventory"    "$(L | jq '.inventoryReads')" "$((reads + 1))"
expect "one restore on a fresh budget"     "$(calls_since "$n")" '[["redeploy","race-old"]]'
expect "one saved attempt"                  "$(wrangler kv key get state --binding WATCHDOG --local --persist-to "$TMP/state" 2>/dev/null | jq '.tries["e2/race"]|length')" 1
set_ '{"inventoryDelayMs":0}'
tick
expect "next tick acquired the lease"       "$(L | jq '.inventoryReads')" "$((reads + 2))"
expect "saved attempt enforces cooldown"    "$(calls_since "$n")" '[["redeploy","race-old"]]'

echo "== paused: an open incident closes only once every watched service is up"
open_issues() { L | jq '[.issues[]|select(.state=="open")]|length'; }
wrangler kv key put paused 1 --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1
set_ '{"services":{"race":{"latest":null,"active":[]}}}'
n=$(ncalls); tick
expect "stopped service keeps the incident open" "$(open_issues)" 1
expect "no actions while paused and stopped"      "$(calls_since "$n")" '[]'
set_ '{"services":{"race":{"latest":"SUCCESS","active":[["race-live","SUCCESS"]]}}}'
tick
expect "all up while paused: incident closed"     "$(open_issues)" 0
expect "closing makes no Railway calls"           "$(calls_since "$n")" '[]'
L | jq -r '.comments[-1].body' | grep -q '^Everything is running again' && ok "paused close text" || bad "paused close text"
wrangler kv key delete paused --binding WATCHDOG --local --persist-to "$TMP/state" > /dev/null 2>&1
tick
expect "resumed on a healthy world: no actions"   "$(calls_since "$n")" '[]'

echo "== secrets never logged"
grep -q -e fake-railway-token -e fake-github-token "$TMP/dev.log" && bad "a token appeared in the Worker log" || ok "no token in the Worker log"

echo "== truncated inventory: guard blocks recovery until view is complete"
set_ '{"services":{"pg3":{"latest":null,"active":[]},"app3":{"latest":null,"active":[]}}}'
n=$(ncalls); issues=$(L | jq '.issues|length'); tick
expect "database restored first, alone (e3)"  "$(calls_since "$n")" '[["redeploy","pg3-old"]]'
expect "incident opens"                        "$(L | jq '.issues|length')" "$((issues + 1))"
set_ '{"truncatedEnvs":["e3"]}'
before=$(kv_state | jq -cS 'del(.read_fail_streak,.truncated_streak,.incomplete_views)')
reads=$(L | jq -c '[.healthReads,.billingReads,.historyReads]')
rf=$(kv_state | jq '.read_fail_streak')
iv=$(kv_state | jq '.incomplete_views')
iviews=$(kv_state | jq '(.incomplete_views // 0)')
fail_streak=$(kv_state | jq '.read_fail_streak')
n=$(ncalls); tick
expect "truncated view: no calls"             "$(calls_since "$n")" '[]'
expect "last issue still open"                "$(L | jq -r '.issues[-1].state')" open
expect "truncated tick counted"               "$(kv_state | jq '.truncated_streak')" 1
expect "no health, billing or deployment-history reads" "$(L | jq -c '[.healthReads,.billingReads,.historyReads]')" "$reads"
expect "saved recovery state preserved" "$(kv_state | jq -cS 'del(.read_fail_streak,.truncated_streak,.incomplete_views)')" "$before"
expect "incomplete view counted alongside truncated streak" "$(kv_state | jq '.incomplete_views')" "$((iv + 1))"
expect "nested truncation leaves read_fail_streak unchanged" "$(kv_state | jq '.read_fail_streak')" "$rf"
expect "no health, billing or history reads"  "$(L | jq -c '[.healthReads,.billingReads,.historyReads]')" "$reads"
expect "saved recovery state preserved"       "$(kv_state | jq -cS 'del(.read_fail_streak,.truncated_streak,.incomplete_views)')" "$before"
expect "incomplete_views advanced alongside truncated_streak" "$(kv_state | jq '.incomplete_views')" "$((iviews + 1))"
expect "read_fail_streak unchanged by truncation" "$(kv_state | jq '.read_fail_streak')" "$fail_streak"
set_ '{"truncatedEnvs":[]}'
set_ '{"services":{"pg3":{"latest":"SUCCESS","active":[["pg3-new","SUCCESS"]]}}}'
n=$(ncalls); tick
expect "full view: app3 restored"             "$(calls_since "$n")" '[["redeploy","app3-old"]]'
set_ '{"services":{"app3":{"latest":"SUCCESS","active":[["app3-new","SUCCESS"]]}}}'
tick
expect "last issue closed"                    "$(L | jq -r '.issues[-1].state')" closed
expect "full view reset the truncated streak" "$(kv_state | jq '.truncated_streak')" 0

echo "== paginated inventory: continuation failure counts one read failure then truncated tick"
# Reset to a fully healthy world before pagination tests.
set_ '{"failRailway":false,"paginateAt":0,"failContinuation":false,"blankCursor":false,"repeatCursor":false}'
n=$(ncalls); tick
expect "healthy world before pagination tests: no calls" "$(calls_since "$n")" '[]'
# Split projects across two pages; fail the continuation request.
set_ '{"paginateAt":2,"failContinuation":true}'
n=$(ncalls); tick
expect "continuation failure: no Railway actions"       "$(calls_since "$n")" '[]'
expect "continuation failure: truncated_streak=1"       "$(kv_state | jq '.truncated_streak')" 1
expect "continuation failure: read_fail_streak=1"       "$(kv_state | jq '.read_fail_streak')" 1
# Allow continuation to succeed; a complete view must reset both streaks.
set_ '{"failContinuation":false,"paginateAt":0}'
tick
expect "complete view resets streaks after failure"     "$(kv_state | jq '.read_fail_streak')" 0
expect "complete view resets truncated streak"          "$(kv_state | jq '.truncated_streak')" 0

echo "== paginated inventory: blank cursor marks tick truncated without incrementing read_fail_streak"
set_ '{"paginateAt":2,"blankCursor":true}'
n=$(ncalls); rf=$(kv_state | jq '.read_fail_streak')
tick
expect "blank cursor: no Railway actions"               "$(calls_since "$n")" '[]'
expect "blank cursor: truncated_streak incremented"     "$(kv_state | jq '.truncated_streak')" 1
expect "blank cursor: read_fail_streak unchanged"       "$(kv_state | jq '.read_fail_streak')" "$rf"
set_ '{"blankCursor":false,"paginateAt":0}'
tick

echo "== paginated inventory: repeated cursor marks tick truncated without incrementing read_fail_streak"
set_ '{"paginateAt":2,"repeatCursor":true}'
n=$(ncalls); rf=$(kv_state | jq '.read_fail_streak')
tick
expect "repeated cursor: no Railway actions"            "$(calls_since "$n")" '[]'
expect "repeated cursor: truncated_streak incremented"  "$(kv_state | jq '.truncated_streak')" 1
expect "repeated cursor: read_fail_streak unchanged"    "$(kv_state | jq '.read_fail_streak')" "$rf"
set_ '{"repeatCursor":false,"paginateAt":0}'
tick
expect "complete view resets truncated streak"          "$(kv_state | jq '.truncated_streak')" 0

echo "== missing Railway token takes precedence over either configuration failure"
set_ '{"failRailway":true}'
tick; tick; tick; tick
state=$(kv_state | jq -cS .)
expect "armed ticks seeded the saved streak" "$(jq '.read_fail_streak' <<< "$state")" 4
stop_dev
printf '%s\n' 'GITHUB_TOKEN=fake-github-token' > "$TMP/unarmed.env"
for invalid in WORKSPACE_ID WATCH; do
  ws=abc-123; watch=$WATCH
  if [ "$invalid" = WORKSPACE_ID ]; then ws='bad id'; else watch='invalid JSON'; fi
  before=$(L) || exit 1
  start_dev "$TMP/unarmed.env" "$ws" "$watch"
  tick
  saved=$(kv_state)
  expect "unarmed with invalid $invalid preserves saved state" "$(jq -cS . <<< "$saved")" "$(jq -cS . <<< "$state")"
  expect "unarmed with invalid $invalid makes no calls or alerts" "$(L)" "$before"
  grep -Fq 'RAILWAY_TOKEN is not set' "$TMP/dev.log" && ok "unarmed tick ran with invalid $invalid" || bad "unarmed tick ran with invalid $invalid"
  stop_dev
done

echo
[ "$fails" -eq 0 ] && echo "ALL PASS" || { echo "$fails FAILED"; tail -40 "$TMP/dev.log"; exit 1; }
