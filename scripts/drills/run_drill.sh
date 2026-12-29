#!/usr/bin/env bash
# Automated Path A planned-failover drill for Mumbai -> Singapore.
# See scripts/drills/README.md for the workflow, evidence formats, and exit codes.

set -euo pipefail

usage() {
  cat <<'EOF'
Usage: run_drill.sh --approve DRILL-YYYYMMDD [--date YYYYMMDD]

Runs the automated planned-failover drill and writes evidence to
results/drills/YYYYMMDD/.

The approval token must match the UTC drill date. Without the exact token,
nothing is created or changed. The workflow stops Mumbai writes, promotes the
Singapore RDS replica, activates DR writes, and stops before any Route 53
traffic change or failback.

Environment inputs:
  PRIMARY_URL, DR_URL       Optional full ALB URLs; derived from Terraform
                            outputs when unset.
  PRIMARY_REGION            default ap-south-1
  DR_REGION                 default ap-southeast-1
  PRIMARY_ASG               default ha-primary-asg
  DR_ASG                    default ha-dr-asg
  PRIMARY_DB                default ha-primary-postgres
  DR_DB_ID                  default ha-dr-postgres
  DR_ACTIVATION_PARAM       default /multi-region-ha/dr/active
  WRITER_DURATION_SECONDS   default 1800
  REPLICATION_MAX_ATTEMPTS  default 6
  REPLICATION_RETRY_SECONDS default 10
EOF
}

DATE_ARG=""
APPROVE_ARG=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --date)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "ERROR: --date requires YYYYMMDD" >&2
        exit 1
      fi
      DATE_ARG="$2"
      shift 2
      ;;
    --date=*)
      DATE_ARG="${1#*=}"
      if [[ -z "$DATE_ARG" ]]; then
        echo "ERROR: --date requires YYYYMMDD" >&2
        exit 1
      fi
      shift
      ;;
    --approve)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "ERROR: --approve requires DRILL-YYYYMMDD" >&2
        exit 1
      fi
      APPROVE_ARG="$2"
      shift 2
      ;;
    --approve=*)
      APPROVE_ARG="${1#*=}"
      if [[ -z "$APPROVE_ARG" ]]; then
        echo "ERROR: --approve requires DRILL-YYYYMMDD" >&2
        exit 1
      fi
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

DRILL_DATE="${DATE_ARG:-${DRILL_DATE:-$(date -u +%Y%m%d)}}"
if [[ ! "$DRILL_DATE" =~ ^[0-9]{8}$ ]]; then
  echo "ERROR: drill date must be YYYYMMDD (got: $DRILL_DATE)" >&2
  exit 1
fi
EXPECTED_APPROVAL="DRILL-${DRILL_DATE}"
if [[ -z "$APPROVE_ARG" ]]; then
  echo "ERROR: --approve ${EXPECTED_APPROVAL} is required; nothing was changed." >&2
  exit 1
fi
if [[ "$APPROVE_ARG" != "$EXPECTED_APPROVAL" ]]; then
  echo "ERROR: approval token does not match the drill date; expected ${EXPECTED_APPROVAL}, got ${APPROVE_ARG}." >&2
  echo "Nothing was changed." >&2
  exit 1
fi

if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "ERROR: python3 or python is required" >&2
  exit 1
fi
if ! "$PYTHON_BIN" - "$DRILL_DATE" <<'PY'
import sys
from datetime import datetime
try:
    datetime.strptime(sys.argv[1], "%Y%m%d")
except ValueError:
    sys.exit(1)
PY
then
  echo "ERROR: invalid calendar date: $DRILL_DATE" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$ROOT"
DRILL_DIR="results/drills/$DRILL_DATE"
if [[ -e "$DRILL_DIR" ]]; then
  echo "ERROR: evidence directory already exists: $DRILL_DIR" >&2
  echo "Archive or rename it before retrying; existing evidence is never overwritten." >&2
  exit 1
fi

for tool in aws curl; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "ERROR: required command not found: $tool" >&2
    exit 1
  fi
done

if [[ -z "${PRIMARY_URL:-}" ]]; then
  if ! command -v terraform >/dev/null 2>&1; then
    echo "ERROR: set PRIMARY_URL or install terraform" >&2
    exit 1
  fi
  if ! primary_dns="$(terraform -chdir=terraform output -raw primary_alb_dns_name 2>/dev/null)"; then
    echo "ERROR: could not read primary_alb_dns_name from Terraform outputs" >&2
    exit 1
  fi
  primary_dns="$(printf '%s' "$primary_dns" | tr -d '\r\n ')"
  if [[ -z "$primary_dns" ]]; then
    echo "ERROR: Terraform output primary_alb_dns_name is empty" >&2
    exit 1
  fi
  PRIMARY_URL="http://${primary_dns}"
fi
if [[ -z "${DR_URL:-}" ]]; then
  if ! command -v terraform >/dev/null 2>&1; then
    echo "ERROR: set DR_URL or install terraform" >&2
    exit 1
  fi
  if ! dr_dns="$(terraform -chdir=terraform output -raw dr_alb_dns_name 2>/dev/null)"; then
    echo "ERROR: could not read dr_alb_dns_name from Terraform outputs" >&2
    exit 1
  fi
  dr_dns="$(printf '%s' "$dr_dns" | tr -d '\r\n ')"
  if [[ -z "$dr_dns" ]]; then
    echo "ERROR: Terraform output dr_alb_dns_name is empty" >&2
    exit 1
  fi
  DR_URL="http://${dr_dns}"
fi
PRIMARY_URL="${PRIMARY_URL%/}"
DR_URL="${DR_URL%/}"
if [[ "$PRIMARY_URL" != http://* && "$PRIMARY_URL" != https://* ]]; then
  echo "ERROR: PRIMARY_URL must start with http:// or https://" >&2
  exit 1
fi
if [[ "$DR_URL" != http://* && "$DR_URL" != https://* ]]; then
  echo "ERROR: DR_URL must start with http:// or https://" >&2
  exit 1
fi
DR_URL_REST="${DR_URL#*://}"
DR_ALB="${DR_URL_REST%%/*}"
DR_ALB="${DR_ALB%%\?*}"
DR_ALB="${DR_ALB%%\#*}"
DR_ALB="${DR_ALB%%:*}"
if [[ -z "$DR_ALB" ]]; then
  echo "ERROR: could not derive DR_ALB from DR_URL=$DR_URL" >&2
  exit 1
fi

PRIMARY_REGION="${PRIMARY_REGION:-ap-south-1}"
DR_REGION="${DR_REGION:-ap-southeast-1}"
PRIMARY_ASG="${PRIMARY_ASG:-ha-primary-asg}"
DR_ASG="${DR_ASG:-ha-dr-asg}"
PRIMARY_DB="${PRIMARY_DB:-ha-primary-postgres}"
DR_DB_ID="${DR_DB_ID:-ha-dr-postgres}"
DR_ACTIVATION_PARAM="${DR_ACTIVATION_PARAM:-/multi-region-ha/dr/active}"
WRITER_DURATION_SECONDS="${WRITER_DURATION_SECONDS:-1800}"
REPLICATION_MAX_ATTEMPTS="${REPLICATION_MAX_ATTEMPTS:-6}"
REPLICATION_RETRY_SECONDS="${REPLICATION_RETRY_SECONDS:-10}"
WRITER_START_TIMEOUT_SECONDS="${WRITER_START_TIMEOUT_SECONDS:-60}"
WRITER_STOP_TIMEOUT_SECONDS="${WRITER_STOP_TIMEOUT_SECONDS:-30}"
FENCE_CONFIRM_TIMEOUT_SECONDS="${FENCE_CONFIRM_TIMEOUT_SECONDS:-90}"
PROMOTION_TIMEOUT_SECONDS="${PROMOTION_TIMEOUT_SECONDS:-1800}"
PROMOTION_POLL_SECONDS="${PROMOTION_POLL_SECONDS:-15}"
PRIMARY_STOP_TIMEOUT_SECONDS="${PRIMARY_STOP_TIMEOUT_SECONDS:-1800}"
PRIMARY_STOP_POLL_SECONDS="${PRIMARY_STOP_POLL_SECONDS:-15}"

validate_number() {
  local name="$1" value="$2" minimum="$3"
  if [[ ! "$value" =~ ^[0-9]+$ ]] || (( value < minimum )); then
    echo "ERROR: $name must be an integer >= $minimum (got: $value)" >&2
    exit 1
  fi
}
validate_number WRITER_DURATION_SECONDS "$WRITER_DURATION_SECONDS" 1
validate_number REPLICATION_MAX_ATTEMPTS "$REPLICATION_MAX_ATTEMPTS" 1
validate_number REPLICATION_RETRY_SECONDS "$REPLICATION_RETRY_SECONDS" 0
validate_number WRITER_START_TIMEOUT_SECONDS "$WRITER_START_TIMEOUT_SECONDS" 1
validate_number WRITER_STOP_TIMEOUT_SECONDS "$WRITER_STOP_TIMEOUT_SECONDS" 1
validate_number FENCE_CONFIRM_TIMEOUT_SECONDS "$FENCE_CONFIRM_TIMEOUT_SECONDS" 1
validate_number PROMOTION_TIMEOUT_SECONDS "$PROMOTION_TIMEOUT_SECONDS" 1
validate_number PROMOTION_POLL_SECONDS "$PROMOTION_POLL_SECONDS" 1
validate_number PRIMARY_STOP_TIMEOUT_SECONDS "$PRIMARY_STOP_TIMEOUT_SECONDS" 1
validate_number PRIMARY_STOP_POLL_SECONDS "$PRIMARY_STOP_POLL_SECONDS" 1

export MSYS_NO_PATHCONV=1
export PRIMARY_URL DR_URL DR_ALB
export PRIMARY_REGION DR_REGION PRIMARY_ASG DR_ASG PRIMARY_DB DR_DB_ID
export DR_ACTIVATION_PARAM
export WRITER_DURATION_SECONDS REPLICATION_MAX_ATTEMPTS REPLICATION_RETRY_SECONDS

RUN_STARTED=0
DRILL_SUCCEEDED=0
WRITER_STARTED=0
WRITER_STOPPED_RECORDED=0
WRITER_PID=""
WRITER_LOG=""
STOP_FILE=""
EVENTS_FILE=""
FAILURE_MESSAGE=""
CURRENT_STEP="startup"

record_event() {
  local event="$1"
  shift
  "$PYTHON_BIN" - "$EVENTS_FILE" "$event" "$@" <<'PY'
import json
import sys
from datetime import datetime, timezone

path, event = sys.argv[1], sys.argv[2]
record = {
    "at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    "event": event,
}
int_fields = {
    "pid",
    "duration_seconds",
    "requests",
    "last_sequence",
    "acknowledged",
    "rejected",
    "last_success_sequence",
    "attempts",
    "seed_records",
}
bool_fields = {"deferred"}
for item in sys.argv[3:]:
    if "=" not in item:
        continue
    key, value = item.split("=", 1)
    if key == "at_utc":
        record[key] = value
    elif key in bool_fields:
        record[key] = value.strip().lower() in ("true", "1", "yes")
    elif key in int_fields and value.strip().isdigit():
        record[key] = int(value.strip())
    else:
        record[key] = value
with open(path, "a", encoding="utf-8", newline="\n") as handle:
    handle.write(json.dumps(record, ensure_ascii=True) + "\n")
    handle.flush()
PY
}

current_utc() {
  "$PYTHON_BIN" -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"))'
}

writer_ready_check() {
  local log="$1"
  [[ -f "$log" ]] || return 1
  "$PYTHON_BIN" - "$log" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
started = False
acknowledged = False
try:
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "start":
            started = True
        status = event.get("status")
        if (
            event.get("event") == "request"
            and str(status) == "201"
            and event.get("note_id") is not None
        ):
            acknowledged = True
except OSError:
    sys.exit(1)
sys.exit(0 if started and acknowledged else 1)
PY
}

writer_end_tsv() {
  local log="$1"
  [[ -f "$log" ]] || return 1
  "$PYTHON_BIN" - "$log" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
end_event = None
try:
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "end":
            end_event = event
except OSError:
    sys.exit(1)
if end_event is None:
    sys.exit(1)
fields = [
    end_event.get("ended_at_utc") or "",
    end_event.get("reason") or "",
    end_event.get("requests", ""),
    end_event.get("last_sequence", ""),
    end_event.get("acknowledged", ""),
    end_event.get("rejected", ""),
    end_event.get("last_success_sequence", ""),
]
print("\t".join(str(item) for item in fields))
PY
}

wait_for_writer_end() {
  local deadline=$((SECONDS + WRITER_STOP_TIMEOUT_SECONDS))
  while (( SECONDS < deadline )); do
    if writer_end_tsv "$WRITER_LOG" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

stop_writer_and_record() {
  local context="${1:-normal}"
  if [[ "$WRITER_STOPPED_RECORDED" -eq 1 ]]; then
    return 0
  fi
  if [[ "$WRITER_STARTED" -ne 1 ]]; then
    record_event "writer_stopped" "status=not_started" "detail=continuous writer was not started"
    WRITER_STOPPED_RECORDED=1
    return 0
  fi
  touch "$STOP_FILE" 2>/dev/null || true
  if ! wait_for_writer_end; then
    if [[ -n "$WRITER_PID" ]] && kill -0 "$WRITER_PID" 2>/dev/null; then
      kill -INT "$WRITER_PID" 2>/dev/null || true
    fi
    if ! wait_for_writer_end; then
      if [[ -n "$WRITER_PID" ]] && kill -0 "$WRITER_PID" 2>/dev/null; then
        kill -TERM "$WRITER_PID" 2>/dev/null || true
      fi
      if ! wait_for_writer_end; then
        if [[ -n "$WRITER_PID" ]] && kill -0 "$WRITER_PID" 2>/dev/null; then
          kill -KILL "$WRITER_PID" 2>/dev/null || true
        fi
        sleep 1
      fi
    fi
  fi
  if [[ -n "$WRITER_PID" ]]; then
    wait "$WRITER_PID" 2>/dev/null || true
  fi
  rm -f "$STOP_FILE"
  local end_tsv
  if end_tsv="$(writer_end_tsv "$WRITER_LOG" 2>/dev/null)"; then
    local ended_at reason requests last_sequence acknowledged rejected last_success_sequence
    IFS=$'\t' read -r ended_at reason requests last_sequence acknowledged rejected last_success_sequence <<< "$end_tsv"
    record_event "writer_stopped" \
      "status=stopped" \
      "detail=continuous writer stopped (${context}); end reason=${reason}" \
      "ended_at_utc=${ended_at}" \
      "reason=${reason}" \
      "requests=${requests}" \
      "last_sequence=${last_sequence}" \
      "acknowledged=${acknowledged}" \
      "rejected=${rejected}" \
      "last_success_sequence=${last_success_sequence}"
    WRITER_STOPPED_RECORDED=1
    return 0
  fi
  record_event "writer_stopped" \
    "status=error" \
    "detail=continuous writer stopped without an end event in continuous-writes.jsonl"
  WRITER_STOPPED_RECORDED=1
  return 1
}

get_asg_desired_capacity() {
  local region="$1" asg="$2" out
  if ! out="$(aws autoscaling describe-auto-scaling-groups \
      --region "$region" --auto-scaling-group-names "$asg" --output json 2>/dev/null)"; then
    return 1
  fi
  printf '%s' "$out" | "$PYTHON_BIN" -c '
import json
import sys

try:
    data = json.load(sys.stdin)
    groups = data.get("AutoScalingGroups") or []
    if not groups:
        sys.exit(1)
    print(groups[0].get("DesiredCapacity", ""))
except Exception:
    sys.exit(1)
'
}

rds_state() {
  local region="$1" db="$2" out
  if ! out="$(aws rds describe-db-instances \
      --region "$region" --db-instance-identifier "$db" --output json 2>/dev/null)"; then
    return 1
  fi
  printf '%s' "$out" | "$PYTHON_BIN" -c '
import json
import sys

try:
    data = json.load(sys.stdin)
    instances = data.get("DBInstances") or []
    if not instances:
        sys.exit(1)
    db = instances[0]
    source = db.get("ReadReplicaSourceDBInstanceIdentifier")
    if source is None:
        source = ""
    status = db.get("DBInstanceStatus") or ""
    print(f"{status}\t{source}")
except Exception:
    sys.exit(1)
'
}

fence_writer_state() {
  local log="$1" fence_at="$2"
  if [[ ! -f "$log" ]]; then
    echo "missing"
    return 0
  fi
  "$PYTHON_BIN" - "$log" "$fence_at" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
fence_at = sys.argv[2]
requests = []
try:
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") != "request":
            continue
        sent = event.get("sent_at_utc") or ""
        if not isinstance(sent, str) or sent < fence_at:
            continue
        requests.append(event)
except OSError:
    print("missing")
    sys.exit(0)
if not requests:
    print("waiting")
    sys.exit(0)

def is_ack(event):
    return str(event.get("status")) == "201" and event.get("note_id") is not None

last = requests[-1]
any_503 = any(str(event.get("status")) == "503" for event in requests)
if is_ack(last):
    print("accepted_after_503" if any_503 else "waiting_ack")
elif any_503:
    print("rejected")
else:
    print("waiting")
PY
}

fail_with() {
  local code="$1"
  shift
  FAILURE_MESSAGE="$*"
  exit "$code"
}

handle_exit() {
  local status="$1"
  trap - EXIT
  if [[ "$RUN_STARTED" -eq 1 && "$DRILL_SUCCEEDED" -ne 1 ]]; then
    set +e
    if [[ "$WRITER_STOPPED_RECORDED" -eq 0 ]]; then
      stop_writer_and_record "failure"
    fi
    local message="${FAILURE_MESSAGE:-failed during ${CURRENT_STEP}}"
    record_event "drill_failed" "status=$status" "detail=$message" 2>/dev/null
    echo "DRILL FAILED (exit $status): $message" >&2
    echo "Partial evidence kept in $DRILL_DIR" >&2
  fi
  exit "$status"
}

trap 'handle_exit $?' EXIT

mkdir -p results/drills
if ! mkdir "$DRILL_DIR"; then
  echo "ERROR: could not create evidence directory $DRILL_DIR" >&2
  exit 1
fi
EVENTS_FILE="$DRILL_DIR/events.jsonl"
WRITER_LOG="$DRILL_DIR/continuous-writes.jsonl"
STOP_FILE="$DRILL_DIR/stop-continuous"
: > "$EVENTS_FILE"
RUN_STARTED=1
CURRENT_STEP="starting drill"
record_event "drill_started" \
  "detail=automated planned failover drill started" \
  "date=$DRILL_DATE" \
  "mode=planned_failover" \
  "primary_region=$PRIMARY_REGION" \
  "dr_region=$DR_REGION" \
  "primary_url=$PRIMARY_URL" \
  "dr_url=$DR_URL" \
  "primary_asg=$PRIMARY_ASG" \
  "dr_asg=$DR_ASG" \
  "primary_db=$PRIMARY_DB" \
  "dr_db_id=$DR_DB_ID" \
  "activation_parameter=$DR_ACTIVATION_PARAM"

CURRENT_STEP="preflight checks"
if bash scripts/drills/preflight.sh --evidence-dir "$DRILL_DIR"; then
  preflight_rc=0
else
  preflight_rc=$?
fi
if [[ "$preflight_rc" -ne 0 ]]; then
  if [[ "$preflight_rc" -eq 2 ]]; then
    record_event "preflight_failed" "status=failed" "detail=preflight.sh reported one or more failed checks"
    fail_with 2 "preflight failed; no infrastructure was changed"
  fi
  record_event "preflight_failed" "status=error" "detail=preflight.sh exited with unexpected status $preflight_rc"
  fail_with 1 "preflight.sh failed with unexpected status $preflight_rc"
fi
record_event "preflight_passed" "detail=all preflight checks passed"

CURRENT_STEP="seeding baseline records"
if ! "$PYTHON_BIN" scripts/seed_primary.py \
    --url "$PRIMARY_URL" \
    --count 25 \
    --out "$DRILL_DIR/seed-manifest.csv"; then
  record_event "baseline_failed" "status=failed" "detail=seed_primary.py failed"
  fail_with 3 "baseline seeding failed"
fi
record_event "baseline_seeded" \
  "detail=25 baseline records inserted through the Mumbai API" \
  "seed_records=25" \
  "manifest=$DRILL_DIR/seed-manifest.csv"

CURRENT_STEP="verifying baseline replication"
attempt=1
replication_ok=0
while (( attempt <= REPLICATION_MAX_ATTEMPTS )); do
  if "$PYTHON_BIN" scripts/verify_replication.py \
      --url "$DR_URL" \
      --manifest "$DRILL_DIR/seed-manifest.csv" \
      --out "$DRILL_DIR/replication-verification.json"; then
    replication_ok=1
    break
  else
    verify_rc=$?
  fi
  if [[ "$verify_rc" -eq 2 && "$attempt" -lt "$REPLICATION_MAX_ATTEMPTS" ]]; then
    echo "Replication not complete (attempt ${attempt}/${REPLICATION_MAX_ATTEMPTS}); waiting ${REPLICATION_RETRY_SECONDS}s."
    sleep "$REPLICATION_RETRY_SECONDS"
    attempt=$((attempt + 1))
    continue
  fi
  if [[ "$verify_rc" -eq 2 ]]; then
    record_event "replication_failed" \
      "status=failed" \
      "detail=missing seed records after ${REPLICATION_MAX_ATTEMPTS} replication attempts" \
      "attempts=$attempt"
    fail_with 3 "all 25 baseline records were not visible in Singapore after ${REPLICATION_MAX_ATTEMPTS} attempts"
  fi
  record_event "replication_failed" \
    "status=error" \
    "detail=verify_replication.py failed with exit status $verify_rc" \
    "attempts=$attempt"
  fail_with 3 "replication verification failed with exit status $verify_rc"
done
if [[ "$replication_ok" -ne 1 ]]; then
  record_event "replication_failed" "status=failed" "detail=replication verification did not succeed"
  fail_with 3 "replication verification did not succeed"
fi
record_event "replication_verified" \
  "detail=all 25 baseline records visible on the Singapore replica" \
  "attempts=$attempt" \
  "report=$DRILL_DIR/replication-verification.json"

CURRENT_STEP="starting continuous writer"
"$PYTHON_BIN" scripts/continuous_writes.py \
  "$PRIMARY_URL" "$WRITER_LOG" "$WRITER_DURATION_SECONDS" "$STOP_FILE" &
WRITER_PID=$!
WRITER_STARTED=1
start_deadline=$((SECONDS + WRITER_START_TIMEOUT_SECONDS))
while true; do
  if writer_ready_check "$WRITER_LOG"; then
    if writer_end_tsv "$WRITER_LOG" >/dev/null 2>&1; then
      fail_with 1 "continuous writer exited before the failover started"
    fi
    break
  fi
  if writer_end_tsv "$WRITER_LOG" >/dev/null 2>&1; then
    fail_with 1 "continuous writer exited before logging a 201 response"
  fi
  if (( SECONDS >= start_deadline )); then
    fail_with 1 "continuous writer did not log start and a 201 response within ${WRITER_START_TIMEOUT_SECONDS}s"
  fi
  sleep 0.5
done
record_event "writer_started" \
  "detail=continuous writer running against Mumbai" \
  "pid=$WRITER_PID" \
  "duration_seconds=$WRITER_DURATION_SECONDS" \
  "log=$WRITER_LOG"

CURRENT_STEP="fencing Mumbai primary"
FENCE_STARTED_AT="$(current_utc)"
record_event "fence_started" \
  "at_utc=$FENCE_STARTED_AT" \
  "detail=scaling Mumbai ASG to 0 and attempting to stop the primary RDS instance"
if bash scripts/dr/fence_primary.sh; then
  fence_rc=0
else
  fence_rc=$?
fi
if ! desired="$(get_asg_desired_capacity "$PRIMARY_REGION" "$PRIMARY_ASG")"; then
  record_event "fence_failed" "status=error" "detail=could not confirm Mumbai ASG desired capacity"
  fail_with 4 "could not confirm Mumbai ASG $PRIMARY_ASG desired capacity after fencing"
fi
if [[ "$desired" != "0" ]]; then
  record_event "fence_failed" \
    "status=failed" \
    "detail=Mumbai ASG desired capacity is $desired after fence_primary.sh, expected 0"
  fail_with 4 "Mumbai ASG $PRIMARY_ASG desired capacity is $desired after fencing, expected 0"
fi
if [[ "$fence_rc" -ne 0 ]]; then
  record_event "primary_db_stop_deferred" \
    "deferred=true" \
    "detail=fence_primary.sh exited $fence_rc; Mumbai ASG is at 0 and primary RDS stop was deferred until after promotion"
fi
fence_deadline=$((SECONDS + FENCE_CONFIRM_TIMEOUT_SECONDS))
while true; do
  writer_state="$(fence_writer_state "$WRITER_LOG" "$FENCE_STARTED_AT")"
  case "$writer_state" in
    rejected)
      break
      ;;
    accepted_after_503)
      record_event "fence_writes_still_accepted" \
        "detail=writer log shows an acknowledged write after a rejected 503 following fencing"
      fail_with 4 "Mumbai primary writes are still being accepted after fencing"
      ;;
  esac
  if (( SECONDS >= fence_deadline )); then
    record_event "fence_writes_still_accepted" \
      "detail=writer log did not show a final rejected 503 within ${FENCE_CONFIRM_TIMEOUT_SECONDS}s (state=${writer_state})"
    fail_with 4 "writer log did not confirm rejected 503 writes after fencing within ${FENCE_CONFIRM_TIMEOUT_SECONDS}s (state=${writer_state})"
  fi
  sleep 1
done
record_event "primary_writes_rejected" \
  "detail=writer log shows rejected 503 writes after fencing"

CURRENT_STEP="promoting Singapore replica"
record_event "promotion_started" \
  "detail=aws rds promote-read-replica --region $DR_REGION --db-instance-identifier $DR_DB_ID"
if ! aws rds promote-read-replica \
    --region "$DR_REGION" \
    --db-instance-identifier "$DR_DB_ID" \
    --output json >/dev/null; then
  record_event "promotion_failed" "status=failed" "detail=promote-read-replica command failed"
  fail_with 4 "promote-read-replica failed for $DR_DB_ID in $DR_REGION"
fi
promotion_deadline=$((SECONDS + PROMOTION_TIMEOUT_SECONDS))
db_status=""
replica_source=""
while true; do
  state=""
  if state="$(rds_state "$DR_REGION" "$DR_DB_ID")"; then
    IFS=$'\t' read -r db_status replica_source <<< "$state"
    if [[ "$db_status" == "available" && -z "$replica_source" ]]; then
      break
    fi
  fi
  if (( SECONDS >= promotion_deadline )); then
    record_event "promotion_failed" \
      "status=timeout" \
      "detail=DR database did not become available without a replica source within ${PROMOTION_TIMEOUT_SECONDS}s (status=${db_status:-unknown})"
    fail_with 4 "promotion of $DR_DB_ID did not complete within ${PROMOTION_TIMEOUT_SECONDS}s (status=${db_status:-unknown}, replica_source=${replica_source:-unknown})"
  fi
  sleep "$PROMOTION_POLL_SECONDS"
done
record_event "promotion_ready" \
  "detail=DR database $DR_DB_ID is available with no replica source" \
  "db_status=$db_status"

CURRENT_STEP="stopping Mumbai primary database"
if ! bash scripts/dr/fence_primary.sh; then
  record_event "fence_recheck_failed" "status=failed" "detail=second fence_primary.sh call failed"
  fail_with 4 "second fence_primary.sh call failed"
fi
primary_stop_deadline=$((SECONDS + PRIMARY_STOP_TIMEOUT_SECONDS))
primary_status=""
while true; do
  state=""
  if state="$(rds_state "$PRIMARY_REGION" "$PRIMARY_DB")"; then
    IFS=$'\t' read -r primary_status primary_source <<< "$state"
    if [[ "$primary_status" == "stopped" ]]; then
      break
    fi
  fi
  if (( SECONDS >= primary_stop_deadline )); then
    record_event "fence_recheck_failed" \
      "status=timeout" \
      "detail=primary database did not reach stopped within ${PRIMARY_STOP_TIMEOUT_SECONDS}s (status=${primary_status:-unknown})"
    fail_with 4 "primary database $PRIMARY_DB did not stop within ${PRIMARY_STOP_TIMEOUT_SECONDS}s (status=${primary_status:-unknown})"
  fi
  sleep "$PRIMARY_STOP_POLL_SECONDS"
done
record_event "fence_rechecked" \
  "detail=primary database $PRIMARY_DB status is stopped" \
  "primary_db_status=stopped"

CURRENT_STEP="activating DR writes"
record_event "activation_started" \
  "detail=running activate_dr.sh against $DR_ALB"
if ! bash scripts/dr/activate_dr.sh; then
  record_event "activation_failed" "status=failed" "detail=activate_dr.sh failed and rolled back activation to false on failure"
  fail_with 4 "activate_dr.sh failed"
fi
record_event "activation_completed" \
  "detail=DR activation set to true and failover canary write verified"

CURRENT_STEP="stopping continuous writer"
if ! stop_writer_and_record "normal"; then
  fail_with 1 "continuous writer stopped without an end event"
fi

CURRENT_STEP="collecting final state"
if ! "$PYTHON_BIN" scripts/drills/collect_metrics.py --evidence-dir "$DRILL_DIR"; then
  fail_with 1 "collect_metrics.py failed"
fi
record_event "final_state_collected" \
  "detail=final-state.json written" \
  "path=$DRILL_DIR/final-state.json"

CURRENT_STEP="generating report"
if "$PYTHON_BIN" scripts/drills/generate_report.py --evidence-dir "$DRILL_DIR"; then
  report_rc=0
else
  report_rc=$?
fi
case "$report_rc" in
  0)
    record_event "report_generated" \
      "status=complete" \
      "detail=report.json written with complete evidence" \
      "path=$DRILL_DIR/report.json"
    ;;
  3)
    record_event "report_generated" \
      "status=incomplete" \
      "detail=report.json written with missing evidence" \
      "path=$DRILL_DIR/report.json"
    fail_with 1 "generate_report.py wrote report.json with missing evidence"
    ;;
  *)
    fail_with 1 "generate_report.py failed with exit code $report_rc"
    ;;
esac
record_event "drill_completed" \
  "status=complete" \
  "detail=planned failover drill completed" \
  "report=$DRILL_DIR/report.json"
printf '\nReport: %s\n' "$DRILL_DIR/report.json"
"$PYTHON_BIN" - "$DRILL_DIR/report.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    report = json.load(handle)
caveats = report.get("caveats") or []
if caveats:
    print("Caveats:")
    for caveat in caveats:
        print(f"- {caveat}")
PY
DRILL_SUCCEEDED=1
exit 0
