#!/bin/zsh
# Daily Czech refresh for the nightly CI run (installed via `make install-czech-job`).
# ceskyflorbal.cz blocks GitHub runners, so this Mac syncs the Czech league to
# Neon and CI builds the pages from there. Log: ~/Library/Logs/floorball-czech-refresh.log
#
# launchd often starts the job right after the Mac wakes up, before the network
# is back. So the job waits until ceskyflorbal.cz answers, and runs the sync again
# when the connection drops in the middle of a run.
set -u
cd "$(dirname "$0")/.." || exit 1

CHECK_URL="${CZECH_JOB_CHECK_URL:-https://www.ceskyflorbal.cz/robots.txt}"
# Longest wait for the network before each attempt, and the pause between checks.
NET_WAIT_SECONDS="${CZECH_JOB_NET_WAIT_SECONDS:-3600}"
NET_POLL_SECONDS="${CZECH_JOB_NET_POLL_SECONDS:-30}"
MAX_ATTEMPTS="${CZECH_JOB_MAX_ATTEMPTS:-3}"
REFRESH_CMD=(${=CZECH_JOB_REFRESH_CMD:-/usr/bin/make refresh-czech-local PYTHON=.venv/bin/python})

log() { echo "--- $(date '+%Y-%m-%d %H:%M:%S') $*"; }

# Any HTTP answer counts: the check is about the connection, not the page.
site_reachable() {
  /usr/bin/curl -sS -o /dev/null --max-time 15 "$CHECK_URL" 2>/dev/null
}

wait_for_network() {
  local waited=0
  until site_reachable; do
    if (( waited >= NET_WAIT_SECONDS )); then
      log "ceskyflorbal.cz not reachable after ${waited}s; giving up"
      return 1
    fi
    (( waited == 0 )) && log "ceskyflorbal.cz not reachable; waiting for the network"
    sleep "$NET_POLL_SECONDS"
    (( waited += NET_POLL_SECONDS ))
  done
  (( waited > 0 )) && log "network back after ${waited}s"
  return 0
}

# .env values may contain characters like "&", so read them line by line
# instead of sourcing the file.
if [ -f .env ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|\#*) continue ;; esac
    export "${line%%=*}=${line#*=}"
  done < .env
fi

echo "=== $(date '+%Y-%m-%d %H:%M:%S') czech refresh ($(git rev-parse --abbrev-ref HEAD))"
run_log="$(mktemp)"
trap 'rm -f "$run_log"' EXIT
rc=1
attempt=1
while (( attempt <= MAX_ATTEMPTS )); do
  if ! wait_for_network; then
    rc=75  # EX_TEMPFAIL: offline, nothing more was synced
    break
  fi
  log "attempt ${attempt}/${MAX_ATTEMPTS}"
  "${REFRESH_CMD[@]}" 2>&1 | tee "$run_log"
  rc=${pipestatus[1]}
  # The women's league and the cups only print a warning when they fail, so a
  # connection lost during those steps leaves the exit code at 0.
  if (( rc == 0 )) && ! grep -q '^\[WARN\] Czech' "$run_log"; then
    break
  fi
  (( rc == 0 )) && rc=1
  if site_reachable; then
    log "sync failed while ceskyflorbal.cz is reachable; not retrying"
    break
  fi
  log "connection lost during the sync"
  (( attempt++ ))
done
echo "=== $(date '+%Y-%m-%d %H:%M:%S') done (exit $rc)"
exit $rc
