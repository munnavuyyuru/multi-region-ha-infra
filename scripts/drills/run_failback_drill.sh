#!/usr/bin/env bash
# Controlled failback drill: active Singapore -> replacement Mumbai database.
# See scripts/drills/README.md for workflow, evidence, and exit codes.

set -euo pipefail

usage() {
  cat <<'EOF'
Usage: run_failback_drill.sh --approve FAILBACK-YYYYMMDD [--date YYYYMMDD]

Runs the controlled failback drill and writes evidence to
results/drills/YYYYMMDD-failback/.

The stack must first be failed over to Singapore: Singapore RDS is promoted
and active, and the old Mumbai application and database are fenced. The
workflow creates a new Mumbai RDS replica from Singapore, verifies the notes
table before and after promotion, fences Singapore, promotes the new Mumbai
database, and stops before any Route 53 traffic change.

The approval token must match the UTC drill date. Without it, nothing is
created or changed.

Environment inputs:
  PRIMARY_URL, DR_URL       Optional ALB base URLs; derived from Terraform
                            outputs when unset.
  PRIMARY_REGION            default ap-south-1
  DR_REGION                 default ap-southeast-1
  PRIMARY_ASG               default ha-primary-asg
  DR_ASG                    default ha-dr-asg
  PRIMARY_DB                default ha-primary-postgres (old, stopped Mumbai DB)
  DR_DB_ID                  default ha-dr-postgres (promoted Singapore DB)
  FAILBACK_DB_ID            default ha-primary-postgres-failback
  DR_ACTIVATION_PARAM       default /multi-region-ha/dr/active
  WRITER_DURATION_SECONDS   default 3600
  PRIMARY_DESIRED_CAPACITY  default 2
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
        echo "ERROR: --approve requires FAILBACK-YYYYMMDD" >&2
        exit 1
      fi
      APPROVE_ARG="$2"
      shift 2
      ;;
    --approve=*)
      APPROVE_ARG="${1#*=}"
      if [[ -z "$APPROVE_ARG" ]]; then
        echo "ERROR: --approve requires FAILBACK-YYYYMMDD" >&2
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
EXPECTED_APPROVAL="FAILBACK-${DRILL_DATE}"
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
DRILL_DIR="results/drills/${DRILL_DATE}-failback"
if [[ -e "$DRILL_DIR" ]]; then
  echo "ERROR: evidence directory already exists: $DRILL_DIR" >&2
  echo "Archive or rename it before retrying; existing evidence is never overwritten." >&2
  exit 1
fi

for tool in aws curl terraform; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "ERROR: required command not found: $tool" >&2
    exit 1
  fi
done

export MSYS_NO_PATHCONV=1

if [[ -z "${PRIMARY_URL:-}" ]]; then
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

PRIMARY_REGION="${PRIMARY_REGION:-ap-south-1}"
DR_REGION="${DR_REGION:-ap-southeast-1}"
PRIMARY_ASG="${PRIMARY_ASG:-ha-primary-asg}"
DR_ASG="${DR_ASG:-ha-dr-asg}"
PRIMARY_DB="${PRIMARY_DB:-ha-primary-postgres}"
DR_DB_ID="${DR_DB_ID:-ha-dr-postgres}"
FAILBACK_DB_ID="${FAILBACK_DB_ID:-ha-primary-postgres-failback}"
DR_ACTIVATION_PARAM="${DR_ACTIVATION_PARAM:-/multi-region-ha/dr/active}"
WRITER_DURATION_SECONDS="${WRITER_DURATION_SECONDS:-3600}"
PRIMARY_DESIRED_CAPACITY="${PRIMARY_DESIRED_CAPACITY:-2}"
WRITER_START_TIMEOUT_SECONDS="${WRITER_START_TIMEOUT_SECONDS:-60}"
WRITER_STOP_TIMEOUT_SECONDS="${WRITER_STOP_TIMEOUT_SECONDS:-30}"
FAILBACK_REPLICA_TIMEOUT_SECONDS="${FAILBACK_REPLICA_TIMEOUT_SECONDS:-1800}"
FAILBACK_REPLICA_POLL_SECONDS="${FAILBACK_REPLICA_POLL_SECONDS:-15}"
TARGET_APP_TIMEOUT_SECONDS="${TARGET_APP_TIMEOUT_SECONDS:-900}"
TARGET_WRITABLE_TIMEOUT_SECONDS="${TARGET_WRITABLE_TIMEOUT_SECONDS:-600}"
CATCHUP_MAX_ATTEMPTS="${CATCHUP_MAX_ATTEMPTS:-30}"
CATCHUP_RETRY_SECONDS="${CATCHUP_RETRY_SECONDS:-10}"
# Target groups keep the 300s ELB deregistration delay, so allow time for it plus instance termination.
ASG_DRAIN_TIMEOUT_SECONDS="${ASG_DRAIN_TIMEOUT_SECONDS:-600}"
PROMOTION_TIMEOUT_SECONDS="${PROMOTION_TIMEOUT_SECONDS:-1800}"
PROMOTION_POLL_SECONDS="${PROMOTION_POLL_SECONDS:-15}"
DB_STOP_TIMEOUT_SECONDS="${DB_STOP_TIMEOUT_SECONDS:-1800}"
DB_STOP_POLL_SECONDS="${DB_STOP_POLL_SECONDS:-15}"
POLL_SECONDS="${POLL_SECONDS:-10}"

validate_number() {
  local name="$1" value="$2" minimum="$3"
  if [[ ! "$value" =~ ^[0-9]+$ ]] || (( value < minimum )); then
    echo "ERROR: $name must be an integer >= $minimum (got: $value)" >&2
    exit 1
  fi
}
validate_number WRITER_DURATION_SECONDS "$WRITER_DURATION_SECONDS" 1
validate_number PRIMARY_DESIRED_CAPACITY "$PRIMARY_DESIRED_CAPACITY" 0
validate_number WRITER_START_TIMEOUT_SECONDS "$WRITER_START_TIMEOUT_SECONDS" 1
validate_number WRITER_STOP_TIMEOUT_SECONDS "$WRITER_STOP_TIMEOUT_SECONDS" 1
validate_number FAILBACK_REPLICA_TIMEOUT_SECONDS "$FAILBACK_REPLICA_TIMEOUT_SECONDS" 1
validate_number FAILBACK_REPLICA_POLL_SECONDS "$FAILBACK_REPLICA_POLL_SECONDS" 1
validate_number TARGET_APP_TIMEOUT_SECONDS "$TARGET_APP_TIMEOUT_SECONDS" 1
validate_number TARGET_WRITABLE_TIMEOUT_SECONDS "$TARGET_WRITABLE_TIMEOUT_SECONDS" 1
validate_number CATCHUP_MAX_ATTEMPTS "$CATCHUP_MAX_ATTEMPTS" 1
validate_number CATCHUP_RETRY_SECONDS "$CATCHUP_RETRY_SECONDS" 0
validate_number ASG_DRAIN_TIMEOUT_SECONDS "$ASG_DRAIN_TIMEOUT_SECONDS" 1
validate_number PROMOTION_TIMEOUT_SECONDS "$PROMOTION_TIMEOUT_SECONDS" 1
validate_number PROMOTION_POLL_SECONDS "$PROMOTION_POLL_SECONDS" 1
validate_number DB_STOP_TIMEOUT_SECONDS "$DB_STOP_TIMEOUT_SECONDS" 1
validate_number DB_STOP_POLL_SECONDS "$DB_STOP_POLL_SECONDS" 1
validate_number POLL_SECONDS "$POLL_SECONDS" 1

export PRIMARY_URL DR_URL PRIMARY_REGION DR_REGION PRIMARY_ASG DR_ASG
export PRIMARY_DB DR_DB_ID FAILBACK_DB_ID DR_ACTIVATION_PARAM
export WRITER_DURATION_SECONDS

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
int_fields = {"canary_note_id", "duration_seconds", "requests", "acknowledged", "rejected", "attempts"}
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
        if (
            event.get("event") == "request"
            and str(event.get("status")) == "201"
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

get_asg_info() {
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
    group = groups[0]
    desired = group.get("DesiredCapacity", "")
    instances = group.get("Instances") or []
    print(f"{desired}\t{len(instances)}")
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
    # Empty middle fields collapse under tab-split read; use placeholders.
    source = db.get("ReadReplicaSourceDBInstanceIdentifier") or "-"
    status = db.get("DBInstanceStatus") or "-"
    endpoint = (db.get("Endpoint") or {}).get("Address") or "-"
    print(f"{status}\t{source}\t{endpoint}")
except Exception:
    sys.exit(1)
'
}

target_read_only_check() {
  "$PYTHON_BIN" - "$PRIMARY_URL" <<'PY'
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

base = sys.argv[1]
def get(path):
    req = Request(base + path, headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8", errors="replace"))
    except HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace"))
        except ValueError:
            body = None
        return exc.code, body
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        return None, str(exc)

health_code, health_body = get("/health")
replica_code, replica_body = get("/api/replica-check")
notes_code, notes_body = get("/api/notes")
ok = (
    health_code == 200
    and isinstance(health_body, dict)
    and health_body.get("status") == "healthy"
    and replica_code == 200
    and isinstance(replica_body, dict)
    and replica_body.get("is_read_replica") is True
    and notes_code == 200
    and isinstance(notes_body, list)
)
print(
    f"health={health_code} replica_check={replica_code} "
    f"is_read_replica={replica_body.get('is_read_replica') if isinstance(replica_body, dict) else None} "
    f"notes={notes_code} notes_count={len(notes_body) if isinstance(notes_body, list) else None}"
)
sys.exit(0 if ok else 1)
PY
}

target_writable_check() {
  "$PYTHON_BIN" - "$PRIMARY_URL" <<'PY'
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

base = sys.argv[1]
def get(path):
    req = Request(base + path, headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8", errors="replace"))
    except HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace"))
        except ValueError:
            body = None
        return exc.code, body
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        return None, str(exc)

health_code, health_body = get("/health")
replica_code, replica_body = get("/api/replica-check")
ok = (
    health_code == 200
    and isinstance(health_body, dict)
    and health_body.get("status") == "healthy"
    and replica_code == 200
    and isinstance(replica_body, dict)
    and replica_body.get("is_read_replica") is False
)
print(
    f"health={health_code} replica_check={replica_code} "
    f"is_read_replica={replica_body.get('is_read_replica') if isinstance(replica_body, dict) else None}"
)
sys.exit(0 if ok else 1)
PY
}

probe_pre_promotion_write() {
  "$PYTHON_BIN" - "$PRIMARY_URL" <<'PY'
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

payload = json.dumps({"content": "pre-promotion-write-probe"}).encode("utf-8")
req = Request(
    sys.argv[1] + "/api/notes",
    data=payload,
    headers={"Content-Type": "application/json", "Accept": "application/json"},
    method="POST",
)
try:
    with urlopen(req, timeout=15) as response:
        status = response.status
        body = response.read().decode("utf-8", errors="replace")
except HTTPError as exc:
    status = exc.code
    body = exc.read().decode("utf-8", errors="replace")
except (URLError, TimeoutError, OSError) as exc:
    print(f"request_failed={exc}")
    sys.exit(1)
print(f"http_status={status} body={body[:200]}")
sys.exit(0 if status == 503 else 1)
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
    record_event "failback_failed" "status=$status" "detail=$message" 2>/dev/null
    echo "FAILBACK FAILED (exit $status): $message" >&2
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
CURRENT_STEP="starting failback drill"
record_event "failback_started" \
  "detail=controlled failback drill started" \
  "date=$DRILL_DATE" \
  "mode=failback" \
  "primary_region=$PRIMARY_REGION" \
  "dr_region=$DR_REGION" \
  "primary_url=$PRIMARY_URL" \
  "dr_url=$DR_URL" \
  "primary_asg=$PRIMARY_ASG" \
  "dr_asg=$DR_ASG" \
  "primary_db=$PRIMARY_DB" \
  "dr_db_id=$DR_DB_ID" \
  "failback_db_id=$FAILBACK_DB_ID" \
  "activation_parameter=$DR_ACTIVATION_PARAM"

CURRENT_STEP="preflight checks"
if "$PYTHON_BIN" scripts/drills/failback_preflight.py --evidence-dir "$DRILL_DIR"; then
  preflight_rc=0
else
  preflight_rc=$?
fi
if [[ "$preflight_rc" -ne 0 ]]; then
  if [[ "$preflight_rc" -eq 2 ]]; then
    record_event "preflight_failed" "status=failed" "detail=preflight reported one or more failed checks"
    fail_with 2 "preflight failed; no infrastructure was changed"
  fi
  record_event "preflight_failed" "status=error" "detail=failback_preflight.py exited with status $preflight_rc"
  fail_with 1 "failback_preflight.py failed with unexpected status $preflight_rc"
fi
record_event "preflight_passed" "detail=all failback preflight checks passed"

CURRENT_STEP="starting continuous writes against Singapore"
"$PYTHON_BIN" scripts/continuous_writes.py \
  "$DR_URL" "$WRITER_LOG" "$WRITER_DURATION_SECONDS" "$STOP_FILE" &
WRITER_PID=$!
WRITER_STARTED=1
start_deadline=$((SECONDS + WRITER_START_TIMEOUT_SECONDS))
while true; do
  if writer_ready_check "$WRITER_LOG"; then
    if writer_end_tsv "$WRITER_LOG" >/dev/null 2>&1; then
      fail_with 1 "continuous writer exited before failback preparation completed"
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
  "detail=continuous writer running against active Singapore" \
  "pid=$WRITER_PID" \
  "duration_seconds=$WRITER_DURATION_SECONDS" \
  "log=$WRITER_LOG"

CURRENT_STEP="provisioning replacement Mumbai replica"
record_event "replica_provision_started" \
  "detail=creating $FAILBACK_DB_ID as a replica of $DR_DB_ID with the Mumbai application kept at 0 instances"
if ! terraform -chdir=terraform apply -auto-approve -input=false -no-color -lock-timeout=60s \
    -var="failback_replica_enabled=true" \
    -var="primary_desired_capacity=0" > "$DRILL_DIR/terraform-failback-create.log" 2>&1; then
  record_event "replica_provision_failed" "status=failed" "detail=terraform apply failed; see terraform-failback-create.log"
  fail_with 5 "terraform apply failed while creating $FAILBACK_DB_ID; see $DRILL_DIR/terraform-failback-create.log"
fi

replica_deadline=$((SECONDS + FAILBACK_REPLICA_TIMEOUT_SECONDS))
failback_status=""
failback_source=""
failback_endpoint=""
while true; do
  if state="$(rds_state "$PRIMARY_REGION" "$FAILBACK_DB_ID")"; then
    IFS=$'\t' read -r failback_status failback_source failback_endpoint <<< "$state"
    if [[ "$failback_status" == "available" && "$failback_source" != "-" && ( "$failback_source" == *":db:${DR_DB_ID}" || "$failback_source" == "$DR_DB_ID" ) ]]; then
      break
    fi
  fi
  if (( SECONDS >= replica_deadline )); then
    record_event "replica_provision_failed" \
      "status=timeout" \
      "detail=$FAILBACK_DB_ID did not become an available replica of $DR_DB_ID within ${FAILBACK_REPLICA_TIMEOUT_SECONDS}s (status=${failback_status:-unknown}, source=${failback_source:-unknown})"
    fail_with 5 "$FAILBACK_DB_ID did not become an available replica of $DR_DB_ID within ${FAILBACK_REPLICA_TIMEOUT_SECONDS}s"
  fi
  sleep "$FAILBACK_REPLICA_POLL_SECONDS"
done
record_event "replica_provisioned" \
  "detail=$FAILBACK_DB_ID is an available Mumbai replica of $DR_DB_ID" \
  "db_id=$FAILBACK_DB_ID" \
  "endpoint=$failback_endpoint" \
  "source=$failback_source"

CURRENT_STEP="waiting for old Mumbai ASG to drain"
asg_deadline=$((SECONDS + ASG_DRAIN_TIMEOUT_SECONDS))
while true; do
  if info="$(get_asg_info "$PRIMARY_REGION" "$PRIMARY_ASG")"; then
    IFS=$'\t' read -r mumbai_desired mumbai_instances <<< "$info"
    if [[ "$mumbai_desired" == "0" && "$mumbai_instances" == "0" ]]; then
      break
    fi
  fi
  if (( SECONDS >= asg_deadline )); then
    fail_with 5 "old Mumbai ASG $PRIMARY_ASG did not drain within ${ASG_DRAIN_TIMEOUT_SECONDS}s"
  fi
  sleep "$POLL_SECONDS"
done
record_event "old_mumbai_asg_drained" "detail=old Mumbai ASG has desired 0 and no instances"

CURRENT_STEP="scaling read-only Mumbai application onto replacement replica"
record_event "target_app_scaling_started" \
  "detail=scaling Mumbai ASG to $PRIMARY_DESIRED_CAPACITY against read-only replacement replica before promotion"
if ! terraform -chdir=terraform apply -auto-approve -input=false -no-color -lock-timeout=60s \
    -var="failback_replica_enabled=true" \
    -var="primary_desired_capacity=$PRIMARY_DESIRED_CAPACITY" > "$DRILL_DIR/terraform-failback-app.log" 2>&1; then
  record_event "target_app_scaling_failed" "status=failed" "detail=terraform apply failed; see terraform-failback-app.log"
  fail_with 5 "terraform apply failed while scaling the Mumbai application"
fi

target_deadline=$((SECONDS + TARGET_APP_TIMEOUT_SECONDS))
target_detail=""
while true; do
  if target_detail="$(target_read_only_check 2>&1)"; then
    break
  fi
  if (( SECONDS >= target_deadline )); then
    record_event "target_app_scaling_failed" \
      "status=timeout" \
      "detail=Mumbai application did not become healthy against the read-only replica within ${TARGET_APP_TIMEOUT_SECONDS}s (${target_detail})"
    fail_with 5 "Mumbai application did not become healthy against the read-only replica within ${TARGET_APP_TIMEOUT_SECONDS}s"
  fi
  sleep "$POLL_SECONDS"
done
record_event "target_app_read_only_ready" \
  "detail=Mumbai application is healthy against the read-only replacement replica" \
  "check=$target_detail"

if probe_detail="$(probe_pre_promotion_write 2>&1)"; then
  record_event "target_pre_promotion_write_blocked" \
    "detail=write probe to read-only Mumbai target was rejected with HTTP 503" \
    "probe=$probe_detail"
else
  record_event "target_pre_promotion_write_blocked" \
    "status=failed" \
    "detail=write probe to Mumbai target was not rejected with HTTP 503" \
    "probe=$probe_detail"
  fail_with 5 "read-only Mumbai target did not reject writes before promotion: $probe_detail"
fi

CURRENT_STEP="stopping source writer before reconciliation"
if ! stop_writer_and_record "before source fence"; then
  fail_with 1 "continuous writer stopped without an end event"
fi

CURRENT_STEP="reconciling notes before promotion"
attempt=1
reconciliation_ok=0
while (( attempt <= CATCHUP_MAX_ATTEMPTS )); do
  set +e
  "$PYTHON_BIN" scripts/drills/verify_reconciliation.py \
    --source-url "$DR_URL" \
    --target-url "$PRIMARY_URL" \
    --writer-log "$WRITER_LOG" \
    --out "$DRILL_DIR/reconciliation-before-promotion.json" \
    --save-source-snapshot "$DRILL_DIR/source-notes-before-fence.json"
  rec_rc=$?
  set -e
  if [[ "$rec_rc" -eq 0 ]]; then
    reconciliation_ok=1
    break
  fi
  if [[ "$rec_rc" -eq 2 && "$attempt" -lt "$CATCHUP_MAX_ATTEMPTS" ]]; then
    echo "Replica reconciliation not caught up (attempt ${attempt}/${CATCHUP_MAX_ATTEMPTS}); waiting ${CATCHUP_RETRY_SECONDS}s."
    sleep "$CATCHUP_RETRY_SECONDS"
    attempt=$((attempt + 1))
    continue
  fi
  record_event "reconciliation_pre_promotion_failed" \
    "status=failed" \
    "detail=source and target notes did not match (exit $rec_rc, attempt $attempt)"
  fail_with 6 "source and target notes did not match before promotion (exit $rec_rc)"
done
if [[ "$reconciliation_ok" -ne 1 ]]; then
  fail_with 6 "source and target notes did not match before promotion"
fi
record_event "reconciliation_pre_promotion_verified" \
  "detail=source and target notes matched exactly before promotion" \
  "attempts=$attempt" \
  "report=$DRILL_DIR/reconciliation-before-promotion.json"

CURRENT_STEP="inspecting replacement replica before promotion"
if ! DR_REGION="$PRIMARY_REGION" DR_DB_ID="$FAILBACK_DB_ID" DR_URL="$PRIMARY_URL" \
    "$PYTHON_BIN" scripts/drills/inspect_replica.py --evidence-dir "$DRILL_DIR"; then
  record_event "replica_state_inspection_failed" "status=failed" "detail=inspect_replica.py failed for the replacement Mumbai replica"
  fail_with 6 "could not inspect the replacement Mumbai replica before promotion"
fi
record_event "replica_state_inspected" \
  "detail=replacement Mumbai replica state captured before promotion" \
  "report=$DRILL_DIR/replica-state-before-promotion.json"

CURRENT_STEP="fencing Singapore"
FENCE_STARTED_AT="$(current_utc)"
record_event "source_fence_started" \
  "at_utc=$FENCE_STARTED_AT" \
  "detail=scaling Singapore ASG to 0 and attempting to stop the Singapore database"
if ! aws autoscaling update-auto-scaling-group \
    --region "$DR_REGION" \
    --auto-scaling-group-name "$DR_ASG" \
    --min-size 0 \
    --desired-capacity 0 >/dev/null; then
  record_event "source_fence_failed" "status=failed" "detail=could not scale Singapore ASG to 0"
  fail_with 7 "could not scale Singapore ASG $DR_ASG to 0"
fi
if ! info="$(get_asg_info "$DR_REGION" "$DR_ASG")"; then
  record_event "source_fence_failed" "status=error" "detail=could not describe Singapore ASG"
  fail_with 7 "could not confirm Singapore ASG $DR_ASG desired capacity"
fi
IFS=$'\t' read -r dr_desired dr_instances <<< "$info"
if [[ "$dr_desired" != "0" ]]; then
  record_event "source_fence_failed" "status=failed" "detail=Singapore ASG desired capacity is $dr_desired, expected 0"
  fail_with 7 "Singapore ASG $DR_ASG desired capacity is $dr_desired, expected 0"
fi
asg_deadline=$((SECONDS + ASG_DRAIN_TIMEOUT_SECONDS))
while true; do
  if info="$(get_asg_info "$DR_REGION" "$DR_ASG")"; then
    IFS=$'\t' read -r dr_desired dr_instances <<< "$info"
    if [[ "$dr_desired" == "0" && "$dr_instances" == "0" ]]; then
      break
    fi
  fi
  if (( SECONDS >= asg_deadline )); then
    record_event "source_fence_failed" \
      "status=timeout" \
      "detail=Singapore ASG did not drain within ${ASG_DRAIN_TIMEOUT_SECONDS}s"
    fail_with 7 "Singapore ASG $DR_ASG did not drain within ${ASG_DRAIN_TIMEOUT_SECONDS}s"
  fi
  sleep "$POLL_SECONDS"
done
record_event "singapore_asg_drained" \
  "detail=Singapore ASG has desired 0 and no application instances"

DB_STOP_DEFERRED="false"
if [[ -f "$DRILL_DIR/singapore-stop-attempt.log" ]]; then
  rm -f "$DRILL_DIR/singapore-stop-attempt.log"
fi
if aws rds stop-db-instance \
    --region "$DR_REGION" \
    --db-instance-identifier "$DR_DB_ID" > "$DRILL_DIR/singapore-stop-attempt.log" 2>&1; then
  record_event "singapore_db_stop_requested" \
    "detail=requested stop of Singapore database before promoting replacement Mumbai replica"
else
  DB_STOP_DEFERRED="true"
  record_event "singapore_db_stop_deferred" \
    "deferred=true" \
    "detail=AWS refused to stop the Singapore database while the replacement Mumbai replica is attached; application path is fenced and DB stop will be retried after promotion"
fi
record_event "source_fenced" \
  "detail=Singapore ASG is at 0 with no application instances; database stop deferred=$DB_STOP_DEFERRED" \
  "deferred=$DB_STOP_DEFERRED"

CURRENT_STEP="promoting replacement Mumbai replica"
record_event "promotion_started" \
  "detail=aws rds promote-read-replica --region $PRIMARY_REGION --db-instance-identifier $FAILBACK_DB_ID"
if ! aws rds promote-read-replica \
    --region "$PRIMARY_REGION" \
    --db-instance-identifier "$FAILBACK_DB_ID" \
    --output json >/dev/null; then
  record_event "promotion_failed" "status=failed" "detail=promote-read-replica command failed"
  fail_with 8 "promote-read-replica failed for $FAILBACK_DB_ID in $PRIMARY_REGION"
fi
promotion_deadline=$((SECONDS + PROMOTION_TIMEOUT_SECONDS))
promotion_status=""
promotion_source=""
while true; do
  if state="$(rds_state "$PRIMARY_REGION" "$FAILBACK_DB_ID")"; then
    IFS=$'\t' read -r promotion_status promotion_source promotion_endpoint <<< "$state"
    if [[ "$promotion_status" == "available" && "$promotion_source" == "-" ]]; then
      break
    fi
  fi
  if (( SECONDS >= promotion_deadline )); then
    record_event "promotion_failed" \
      "status=timeout" \
      "detail=$FAILBACK_DB_ID did not become available without a replica source within ${PROMOTION_TIMEOUT_SECONDS}s (status=${promotion_status:-unknown})"
    fail_with 8 "promotion of $FAILBACK_DB_ID did not complete within ${PROMOTION_TIMEOUT_SECONDS}s"
  fi
  sleep "$PROMOTION_POLL_SECONDS"
done
record_event "promotion_ready" \
  "detail=replacement Mumbai database $FAILBACK_DB_ID is available with no replica source" \
  "db_status=$promotion_status"

CURRENT_STEP="stopping Singapore database"
db_stop_deadline=$((SECONDS + DB_STOP_TIMEOUT_SECONDS))
sg_status=""
while true; do
  if state="$(rds_state "$DR_REGION" "$DR_DB_ID")"; then
    IFS=$'\t' read -r sg_status sg_source _ <<< "$state"
    if [[ "$sg_status" == "stopped" ]]; then
      break
    fi
    if [[ "$sg_status" == "available" ]]; then
      aws rds stop-db-instance \
        --region "$DR_REGION" \
        --db-instance-identifier "$DR_DB_ID" >/dev/null 2>&1 || true
    fi
  fi
  if (( SECONDS >= db_stop_deadline )); then
    record_event "source_db_stop_failed" \
      "status=timeout" \
      "detail=Singapore database $DR_DB_ID did not stop within ${DB_STOP_TIMEOUT_SECONDS}s (status=${sg_status:-unknown})"
    fail_with 8 "Singapore database $DR_DB_ID did not stop within ${DB_STOP_TIMEOUT_SECONDS}s"
  fi
  sleep "$DB_STOP_POLL_SECONDS"
done
record_event "source_db_stopped" \
  "detail=old Singapore database $DR_DB_ID is stopped" \
  "db_status=stopped"

CURRENT_STEP="disabling DR activation"
if ! aws ssm put-parameter \
    --region "$DR_REGION" \
    --name "$DR_ACTIVATION_PARAM" \
    --type String \
    --value "false" \
    --overwrite >/dev/null; then
  record_event "activation_disable_failed" "status=failed" "detail=could not set DR activation parameter to false"
  fail_with 8 "could not set $DR_ACTIVATION_PARAM to false"
fi
activation_value="$(aws ssm get-parameter --region "$DR_REGION" --name "$DR_ACTIVATION_PARAM" --query 'Parameter.Value' --output text 2>/dev/null | tr -d '\r\n')"
if [[ "$activation_value" != "false" ]]; then
  record_event "activation_disable_failed" "status=failed" "detail=DR activation parameter is ${activation_value:-unknown}"
  fail_with 8 "DR activation parameter is ${activation_value:-unknown}, expected false"
fi
record_event "activation_disabled" \
  "detail=Singapore DR activation parameter is false" \
  "parameter=$DR_ACTIVATION_PARAM" \
  "value=false"

CURRENT_STEP="waiting for Mumbai application to become writable"
writable_deadline=$((SECONDS + TARGET_WRITABLE_TIMEOUT_SECONDS))
writable_detail=""
while true; do
  if writable_detail="$(target_writable_check 2>&1)"; then
    break
  fi
  if (( SECONDS >= writable_deadline )); then
    record_event "target_writable_failed" \
      "status=timeout" \
      "detail=Mumbai application did not report a writable database within ${TARGET_WRITABLE_TIMEOUT_SECONDS}s (${writable_detail})"
    fail_with 8 "Mumbai application did not report a writable database within ${TARGET_WRITABLE_TIMEOUT_SECONDS}s"
  fi
  sleep "$POLL_SECONDS"
done
record_event "target_writable_verified" \
  "detail=Mumbai application reports a healthy writable database" \
  "check=$writable_detail"

CURRENT_STEP="reconciling notes after promotion"
set +e
"$PYTHON_BIN" scripts/drills/verify_reconciliation.py \
  --source-snapshot "$DRILL_DIR/source-notes-before-fence.json" \
  --target-url "$PRIMARY_URL" \
  --writer-log "$WRITER_LOG" \
  --out "$DRILL_DIR/reconciliation-after-promotion.json"
post_rec_rc=$?
set -e
if [[ "$post_rec_rc" -ne 0 ]]; then
  record_event "reconciliation_post_promotion_failed" \
    "status=failed" \
    "detail=promoted Mumbai notes did not match the pre-fence source snapshot (exit $post_rec_rc)"
  fail_with 8 "promoted Mumbai notes did not match the pre-fence source snapshot (exit $post_rec_rc)"
fi
record_event "reconciliation_post_promotion_verified" \
  "detail=promoted Mumbai notes match the pre-fence Singapore snapshot exactly" \
  "report=$DRILL_DIR/reconciliation-after-promotion.json"

CURRENT_STEP="creating Mumbai canary write"
CANARY_CONTENT="failback-canary-$(date -u +%Y%m%dT%H%M%SZ)"
if ! canary_tsv="$("$PYTHON_BIN" - "$PRIMARY_URL" "$CANARY_CONTENT" "$DRILL_DIR/failback-canary.json" <<'PY'
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

base, content, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
payload = json.dumps({"content": content}).encode("utf-8")
req = Request(
    base + "/api/notes",
    data=payload,
    headers={"Content-Type": "application/json", "Accept": "application/json"},
    method="POST",
)
try:
    with urlopen(req, timeout=20) as response:
        status = response.status
        raw = response.read().decode("utf-8", errors="replace")
except HTTPError as exc:
    print(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:300]}", file=sys.stderr)
    sys.exit(1)
except (URLError, TimeoutError, OSError) as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(1)
try:
    body = json.loads(raw)
except ValueError:
    print(f"invalid JSON from canary write: {raw[:300]}", file=sys.stderr)
    sys.exit(1)
if status != 201 or not isinstance(body, dict) or body.get("id") is None:
    print(f"unexpected canary response: HTTP {status} {raw[:300]}", file=sys.stderr)
    sys.exit(1)
with open(out_path, "w", encoding="utf-8", newline="\n") as handle:
    json.dump({"http_status": status, "note": body}, handle, indent=2)
    handle.write("\n")
print(f"{body.get('id')}\t{body.get('created_at') or ''}")
PY
)"; then
  record_event "mumbai_canary_failed" "status=failed" "detail=canary write through Mumbai ALB failed"
  fail_with 9 "canary write through the Mumbai ALB failed"
fi
IFS=$'\t' read -r CANARY_NOTE_ID CANARY_CREATED_AT <<< "$canary_tsv"
if ! "$PYTHON_BIN" - "$PRIMARY_URL" "$CANARY_NOTE_ID" "$CANARY_CONTENT" <<'PY'
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

base, note_id, content = sys.argv[1], sys.argv[2], sys.argv[3]
req = Request(f"{base}/api/notes/{note_id}", headers={"Accept": "application/json"})
try:
    with urlopen(req, timeout=20) as response:
        body = json.loads(response.read().decode("utf-8", errors="replace"))
except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
    print(f"read-back failed: {exc}", file=sys.stderr)
    sys.exit(1)
if not isinstance(body, dict) or body.get("content") != content:
    print(f"read-back content mismatch: {body}", file=sys.stderr)
    sys.exit(1)
PY
then
  record_event "mumbai_canary_failed" "status=failed" "detail=canary note read-back through Mumbai ALB failed"
  fail_with 9 "canary note read-back through the Mumbai ALB failed"
fi
record_event "mumbai_canary_created" \
  "detail=canary note created through Mumbai ALB" \
  "content=$CANARY_CONTENT" \
  "canary_note_id=$CANARY_NOTE_ID" \
  "canary_created_at=$CANARY_CREATED_AT"
record_event "mumbai_canary_readback_verified" \
  "detail=canary note was readable through Mumbai ALB" \
  "canary_note_id=$CANARY_NOTE_ID"

CURRENT_STEP="collecting final state"
if ! "$PYTHON_BIN" scripts/drills/collect_failback_state.py --evidence-dir "$DRILL_DIR"; then
  fail_with 10 "collect_failback_state.py failed"
fi
record_event "final_state_collected" \
  "detail=final-state.json written" \
  "path=$DRILL_DIR/final-state.json"

CURRENT_STEP="generating failback report"
set +e
"$PYTHON_BIN" scripts/drills/generate_failback_report.py --evidence-dir "$DRILL_DIR"
report_rc=$?
set -e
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
    fail_with 10 "generate_failback_report.py wrote report.json with missing evidence"
    ;;
  *)
    fail_with 10 "generate_failback_report.py failed with exit code $report_rc"
    ;;
esac
record_event "failback_completed" \
  "status=complete" \
  "detail=controlled failback drill completed; Route 53 traffic was not switched" \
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
