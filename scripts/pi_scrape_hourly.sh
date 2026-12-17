#!/usr/bin/env zsh
# Canonical launchd runner for the production local scraper.
# Deploy with: install -m 0755 scripts/pi_scrape_hourly.sh \
#   output/local-scraper/run_prod_scrape.sh
set -uo pipefail

MAIN="${SCRAPER_MAIN:-/Users/risingtidesdev/dev/risingtides-campaign-hub}"
WT="${SCRAPER_WORKTREE:-/Users/risingtidesdev/dev/rt-scraper-prod}"
BASE_PY="${SCRAPER_BASE_PYTHON:-/opt/homebrew/opt/python@3.14/bin/python3.14}"
RUNTIME_ROOT="$MAIN/output/local-scraper"
VENV_ROOT="$RUNTIME_ROOT/prod-venvs"
CURRENT_VENV="$RUNTIME_ROOT/prod-venv"
STATUS="$RUNTIME_ROOT/SCRAPER_STATUS.json"
RUNNER_LOCK="$RUNTIME_ROOT/runner.lock"
LOCK_HELD=0
FREEZE_TMP=""
LOCK_INODE=""
# The scrape gets a whole-process-group deadline like fetch and provision. Real
# runs take 8-42 minutes (12-04..12-17); 90 minutes leaves room without letting a
# hung child hold the next slot.
SCRAPE_TIMEOUT="${SCRAPER_SCRAPE_TIMEOUT_SECONDS:-5400}"
# Optional host program the wrapper calls (with the stage as its only argument)
# when it refuses to run because of a lock it cannot judge, or because the
# installed copy drifted. It must return quickly; it only asks the host's outside
# reconciler to look now. The wrapper itself still never removes a stale lock.
RECOVERY_HOOK="${SCRAPER_RECOVERY_HOOK:-}"
# Last-known-good rollback: the source revision of the last run that finished,
# and a pin record "<bad main sha> <good sha>" while main is held back.
GOOD_SHA_FILE="$RUNTIME_ROOT/last-good-sha"
PIN_FILE="$RUNTIME_ROOT/pinned-sha"
SOURCE_SHA=""
PINNED=false

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
boot_id() { sysctl -n kern.bootsessionuuid 2>/dev/null || print -r -- unknown; }

recovery_handoff() {  # $1=stage
  [[ -n "$RECOVERY_HOOK" ]] || return 0
  if [[ ! -x "$RECOVERY_HOOK" ]]; then
    print -u2 -- "[pi_scrape_hourly] warn: recovery hook not executable: $RECOVERY_HOOK at $(stamp)"
    return 0
  fi
  "$RECOVERY_HOOK" "$1" </dev/null >/dev/null 2>&1 \
    || print -u2 -- "[pi_scrape_hourly] warn: recovery hook failed for $1 at $(stamp)"
  return 0
}

write_status() {  # $1=ok(true|false|null) $2=stage $3=rc
  mkdir -p "${STATUS:h}"
  local tmp="${STATUS}.tmp.$$"
  local extra=""
  [[ -n "$SOURCE_SHA" ]] && extra=", \"sha\": \"$SOURCE_SHA\", \"pinned\": $PINNED"
  print -r -- "{\"ok\": $1, \"stage\": \"$2\", \"rc\": ${3:-0}, \"at\": \"$(stamp)\"$extra}" > "$tmp"
  mv -f "$tmp" "$STATUS"
}

cleanup() {
  [[ -n "$FREEZE_TMP" ]] && rm -f "$FREEZE_TMP"
  if [[ $LOCK_HELD -eq 1 && -d "$RUNNER_LOCK" ]]; then
    local owner="" inode=""
    [[ -f "$RUNNER_LOCK/pid" ]] && owner=$(<"$RUNNER_LOCK/pid")
    inode=$(stat -f %i "$RUNNER_LOCK" 2>/dev/null || true)
    if [[ "$owner" == "$$" && "$inode" == "$LOCK_INODE" ]]; then
      rm -f "$RUNNER_LOCK/boot" "$RUNNER_LOCK/reason" "$RUNNER_LOCK/pid"
      rmdir "$RUNNER_LOCK" 2>/dev/null || true
    fi
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail() {  # $1=stage $2=rc
  write_status false "$1" "${2:-1}"
  print -u2 -- "[pi_scrape_hourly] FAILED stage=$1 rc=${2:-1} at $(stamp)"
  [[ "$1" == runner-drift ]] && recovery_handoff "$1"
  exit "${2:-1}"
}

keep_tombstone() {  # $1=stage: leave the lock behind, and say why, for reconciliation
  LOCK_HELD=0
  print -r -- "children-unknown stage=$1 at $(stamp)" > "$RUNNER_LOCK/reason" 2>/dev/null || true
}

refuse_lock() {  # $1=stage $2=ok(false|null) $3=message: exit 75 with a status line
  local stage="$1" prior=""
  [[ -f "$STATUS" ]] && prior=$(<"$STATUS")
  # The outside reconciler refuses a lock whose run ended children-unknown; never hide that.
  [[ "$stage" != lock-busy && "$prior" == *children-unknown* ]] && stage="$stage-after-children-unknown"
  # lock-busy: a live run owns SCRAPER_STATUS.json; leave its line alone.
  [[ "$stage" != lock-busy ]] && write_status "$2" "$stage" 75
  print -u2 -- "[pi_scrape_hourly] $3 (stage=$stage) at $(stamp)"
  [[ "$stage" != lock-busy ]] && recovery_handoff "$stage"
  exit 75
}

bounded_run() {  # $1=whole-process-group deadline in seconds; rest=command
  local deadline="$1"
  shift
  "$BASE_PY" - "$deadline" "$@" <<'PY_BOUNDED'
import os
import signal
import subprocess
import sys
import time


def live_group_members(pgid):
    try:
        output = subprocess.run(
            ['ps', '-axo', 'pid=,pgid=,stat='],
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    members = []
    for row in output.splitlines():
        fields = row.split()
        if len(fields) >= 3 and fields[1].isdigit() and int(fields[1]) == pgid:
            if not fields[2].startswith('Z'):
                if not fields[0].isdigit():
                    return None
                members.append(int(fields[0]))
    return members

proc = subprocess.Popen(sys.argv[2:], start_new_session=True)
try:
    rc = proc.wait(timeout=int(sys.argv[1]))
except subprocess.TimeoutExpired:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    # A shell can exit on TERM while its pip child ignores it. Kill and drain
    # the whole session even when the direct child has already exited.
    try:
        members = live_group_members(proc.pid)
        if members is None or members:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if proc.poll() is None:
            proc.wait(timeout=5)
        deadline = time.monotonic() + 5
        while True:
            members = live_group_members(proc.pid)
            if members == []:
                rc = 124
                break
            if time.monotonic() >= deadline:
                rc = 125  # Quiescence unproven: caller must retain runner lock.
                break
            time.sleep(0.1)
    except (OSError, subprocess.SubprocessError, ValueError):
        rc = 125
sys.exit(rc)
PY_BOUNDED
}

source_is_clean() {
  [[ "$(git rev-parse HEAD)" == "$source_sha" && -z "$(git status --porcelain --untracked-files=no)" ]]
}

acquire_runner_lock() {
  mkdir -p "$RUNTIME_ROOT"
  if mkdir "$RUNNER_LOCK" 2>/dev/null; then
    print -r -- "$$" > "$RUNNER_LOCK/pid"
    print -r -- "$(boot_id)" > "$RUNNER_LOCK/boot"
    print -r -- "running since $(stamp)" > "$RUNNER_LOCK/reason"
    LOCK_INODE=$(stat -f %i "$RUNNER_LOCK")
    LOCK_HELD=1
    return 0
  fi

  local owner=""
  local attempt
  # The lock owner creates the directory before publishing its PID. Wait for
  # that publication window; an ownerless/invalid lock is ambiguous and must
  # fail closed rather than being deleted under a live process.
  for attempt in {1..20}; do
    [[ -f "$RUNNER_LOCK/pid" ]] && owner=$(<"$RUNNER_LOCK/pid")
    [[ "$owner" == <-> ]] && break
    sleep 0.1
  done
  if [[ "$owner" != <-> ]]; then
    refuse_lock lock-ambiguous false "ambiguous runner lock; refusing to start"
  fi
  local lock_boot="" why="" earlier_boot=0
  [[ -f "$RUNNER_LOCK/boot" ]] && lock_boot=$(<"$RUNNER_LOCK/boot")
  [[ -f "$RUNNER_LOCK/reason" ]] && why=$(<"$RUNNER_LOCK/reason")
  # A pid from an earlier boot can be reused by an unrelated process: never "busy".
  [[ -n "$lock_boot" && "$lock_boot" != "$(boot_id)" ]] && earlier_boot=1
  if [[ $earlier_boot -eq 0 ]] && kill -0 "$owner" 2>/dev/null; then
    refuse_lock lock-busy null "already running as pid=$owner"
  fi
  [[ $earlier_boot -eq 1 ]] && why="${why:+$why; }from an earlier boot"
  refuse_lock lock-stale false "stale runner lock pid=$owner${why:+ ($why)}; handed to the outside reconciler"
}

acquire_runner_lock
# The last run's status, read before this run overwrites it (rollback uses it).
prior_status=""
[[ -f "$STATUS" ]] && prior_status=$(<"$STATUS")
write_status null "starting" 0

[[ -x "$BASE_PY" ]] || fail "base-python-missing" 1
[[ -d "$WT/.git" || -f "$WT/.git" ]] || fail "worktree-missing" 1
cd "$WT" || fail "worktree-cd" 1

# Production source remains a hard-reset deployment worktree.
bounded_run 90 git fetch origin --quiet 2>/dev/null
fetch_rc=$?
if [[ $fetch_rc -eq 125 ]]; then
  keep_tombstone "fetch-children-unknown"  # Keep the lock until descendants are reconciled.
  fail "fetch-children-unknown" 125
fi
[[ $fetch_rc -eq 0 ]] || print -u2 -- "[pi_scrape_hourly] warn: git fetch failed or timed out; using cached origin/main"
git reset --hard origin/main --quiet 2>/dev/null || fail "git-reset" 1
git clean -fdq -e .venv -e output 2>/dev/null || fail "git-clean" 1

# Last-known-good rollback. A run on main that fails at run time (scrape-exit,
# export-exit, scrape-timeout) makes the next run use the last revision that
# finished, and says so. The pin ends by itself when main moves on, or when the
# old revision fails the same way (then the cause is not the code, so main runs
# again). Only when the launcher, requirements, provisioner and runtime guard are
# identical in both revisions, so the provisioned runtime stays the same.
main_sha=$(git rev-parse HEAD) || fail "source-inspect" 1
prior_sha=""
[[ "$prior_status" == *'"sha": "'* ]] && prior_sha=${${prior_status#*\"sha\": \"}%%\"*}
prior_runtime_failure=0
[[ "$prior_status" == *'"stage": "'(scrape-exit|export-exit|scrape-timeout)'"'* ]] && prior_runtime_failure=1
good_sha=""
[[ -f "$GOOD_SHA_FILE" ]] && good_sha=$(<"$GOOD_SHA_FILE")
pin_bad="" pin_good=""
[[ -f "$PIN_FILE" ]] && read -r pin_bad pin_good < "$PIN_FILE"
if [[ -n "$pin_bad" ]]; then
  if [[ "$pin_bad" != "$main_sha" ]]; then
    print -u2 -- "[pi_scrape_hourly] rollback ended: main moved to ${main_sha[1,12]} at $(stamp)"
    pin_bad="" pin_good=""
  elif [[ $prior_runtime_failure -eq 1 && "$prior_sha" == "$pin_good" ]]; then
    print -u2 -- "[pi_scrape_hourly] rollback ended: last good ${pin_good[1,12]} failed too; running main at $(stamp)"
    pin_bad="" pin_good=""
  fi
  [[ -z "$pin_bad" ]] && command rm -f -- "$PIN_FILE"
elif [[ $prior_runtime_failure -eq 1 && "$prior_sha" == "$main_sha" \
        && ${#good_sha} -eq 40 && "$good_sha" != *[^0-9a-f]* && "$good_sha" != "$main_sha" ]] \
     && git cat-file -e "$good_sha^{commit}" 2>/dev/null \
     && git diff --quiet "$good_sha" "$main_sha" -- scripts/pi_scrape_hourly.sh requirements.txt \
          scripts/provision_scraper_runtime.sh scripts/check_scraper_runtime.py 2>/dev/null; then
  print -r -- "$main_sha $good_sha" > "$PIN_FILE"
  pin_bad=$main_sha pin_good=$good_sha
fi
if [[ -n "$pin_good" ]]; then
  git reset --hard "$pin_good" --quiet 2>/dev/null || fail "git-reset-pinned" 1
  PINNED=true
  print -u2 -- "[pi_scrape_hourly] ROLLBACK: main ${pin_bad[1,12]} failed at run time; running last good ${pin_good[1,12]} at $(stamp)"
fi
SOURCE_SHA=$(git rev-parse HEAD) || fail "source-inspect" 1

REQ="$WT/requirements.txt"
GUARD="$WT/scripts/check_scraper_runtime.py"
CANONICAL="$WT/scripts/pi_scrape_hourly.sh"
[[ -f "$REQ" ]] || fail "requirements-missing" 1
[[ -f "$GUARD" ]] || fail "runtime-guard-missing" 1
[[ -f "$CANONICAL" ]] || fail "canonical-runner-missing" 1
PROVISIONER="$WT/scripts/provision_scraper_runtime.sh"
[[ -f "$PROVISIONER" ]] || fail "runtime-provisioner-missing" 1

# launchd executes an installed copy under output/. Refuse invisible launcher
# edits by comparing it with the reset production source, not the dev checkout.
if [[ "${0:A}" != "${CANONICAL:A}" ]]; then
  deployed_sha=$(shasum -a 256 "${0:A}" | awk '{print $1}')
  canonical_sha=$(shasum -a 256 "$CANONICAL" | awk '{print $1}')
  [[ "$deployed_sha" == "$canonical_sha" ]] || fail "runner-drift" 1
fi

source_sha=$(git rev-parse HEAD) || fail "source-inspect" 1
fingerprint="$($BASE_PY "$GUARD" --requirements "$REQ" --fingerprint)" || fail "runtime-fingerprint" 1
EXPECTED_VENV="$VENV_ROOT/$fingerprint"
if [[ ! -f "$EXPECTED_VENV/.complete" ]]; then
  # Only a base-Python drift at the same deployed source may self-heal.
  [[ -L "$CURRENT_VENV" ]] || fail "runtime-not-provisioned" 1
  prior_venv="$($BASE_PY -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$CURRENT_VENV")" || fail "runtime-inspect" 1
  [[ "$prior_venv" == "$VENV_ROOT"/* && -f "$prior_venv/.complete" ]] || fail "runtime-not-provisioned" 1
  prior_source=""
  [[ -f "$prior_venv/.source-at-provision" ]] && prior_source=$(<"$prior_venv/.source-at-provision")
  if [[ "$prior_source" != "$source_sha" ]]; then
    attestation="$RUNTIME_ROOT/source-attestations/$source_sha.${prior_venv:t}"
    [[ -f "$prior_venv/.scraper-runtime-freeze.txt" && -f "$attestation" ]] || fail "runtime-source-changed" 1
    freeze_sha=$(shasum -a 256 "$prior_venv/.scraper-runtime-freeze.txt" | awk '{print $1}')
    [[ "$(<"$attestation")" == "$freeze_sha" ]] || fail "runtime-source-changed" 1
  fi
  free_kib=$(df -Pk "$RUNTIME_ROOT" | awk 'NR==2 {print $4}')
  [[ "$free_kib" == <-> && "$free_kib" -ge 8388608 ]] || fail "runtime-capacity" 1
  provision_timeout="${SCRAPER_REPROVISION_TIMEOUT_SECONDS:-600}"
  [[ "$provision_timeout" == <-> && "$provision_timeout" -ge 1 && "$provision_timeout" -le 600 ]] || fail "runtime-timeout-config" 1
  SCRAPER_RUNNER_LOCK_OWNER_PID="$$" SCRAPER_EXPECTED_SOURCE_SHA="$source_sha" \
    bounded_run "$provision_timeout" "$PROVISIONER" --held-lock
  provision_rc=$?
  if [[ $provision_rc -eq 125 ]]; then
    keep_tombstone "runtime-reprovision-children-unknown"  # Keep the lock until descendants are reconciled.
    fail "runtime-reprovision-children-unknown" 125
  fi
  [[ $provision_rc -ne 124 ]] || fail "runtime-reprovision-timeout" 124
  [[ $provision_rc -eq 0 ]] || fail "runtime-reprovision" "$provision_rc"
  source_is_clean || fail "runtime-source-changed" 1
  [[ -f "$EXPECTED_VENV/.complete" ]] || fail "runtime-not-provisioned" 1
fi
[[ "$SCRAPE_TIMEOUT" == <-> && "$SCRAPE_TIMEOUT" -ge 60 && "$SCRAPE_TIMEOUT" -le 14400 ]] || fail "scrape-timeout-config" 1
[[ -L "$CURRENT_VENV" ]] || fail "runtime-not-active" 1
active_venv="$($BASE_PY -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$CURRENT_VENV")" || fail "runtime-inspect" 1
[[ "$active_venv" == "$EXPECTED_VENV" ]] || fail "runtime-release-mismatch" 1

PY="$CURRENT_VENV/bin/python"
"$PY" "$GUARD" --requirements "$REQ" || fail "dependency-drift" 1
"$PY" -m pip check || fail "pip-check" 1

# Detect any mutation after provisioning, including loose-range dependencies.
FREEZE_TMP="$RUNTIME_ROOT/.runtime-freeze.$$"
"$PY" -m pip freeze --all | LC_ALL=C sort > "$FREEZE_TMP" || fail "freeze-inspect" 1
cmp -s "$FREEZE_TMP" "$EXPECTED_VENV/.scraper-runtime-freeze.txt" || fail "runtime-mutated" 1
rm -f "$FREEZE_TMP"
FREEZE_TMP=""

source_is_clean || fail "runtime-source-changed" 1

write_status null "scraping" 0
bounded_run "$SCRAPE_TIMEOUT" "$PY" scripts/pi_active_campaigns_scrape.py --run --write-report --export --no-proxy
rc=$?
if [[ $rc -eq 125 ]]; then
  keep_tombstone "scrape-children-unknown"  # Keep the lock until descendants are reconciled.
  fail "scrape-children-unknown" 125
fi
[[ $rc -eq 124 ]] && fail "scrape-timeout" 124
if [[ $rc -eq 76 ]]; then
  write_status null "skipped" 0
  print -- "[pi_scrape_hourly] skipped: another scrape owns the Hub lease or the run lock at $(stamp)"
  exit 0
fi
[[ $rc -eq 77 ]] && fail "export-exit" "$rc"
# 78: the database stayed down or lacks a column. Not a code failure, so the
# stage stays out of the rollback list above and never pins old code; the
# next slot (or the hub's stale-TikTok catch-up) is the retry.
[[ $rc -eq 78 ]] && fail "env-unavailable" "$rc"
[[ $rc -eq 0 ]] || fail "scrape-exit" "$rc"

print -r -- "$source_sha" > "$GOOD_SHA_FILE.tmp.$$" && mv -f "$GOOD_SHA_FILE.tmp.$$" "$GOOD_SHA_FILE"
write_status true "completed" 0
print -- "[pi_scrape_hourly] ok at $(stamp)"
