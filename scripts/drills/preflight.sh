#!/usr/bin/env bash
# Read-only readiness checks for the planned Path A DR drill.
# Writes <evidence-dir>/preflight.json and never changes AWS, SSM, DNS, or application data.

set -euo pipefail

usage() {
  cat <<'EOF'
Usage: preflight.sh --evidence-dir DIR

Runs read-only checks before the automated Path A failover drill and writes
<DIR>/preflight.json. Exits 0 when every check passes, 2 when any check fails,
and 1 for script or setup errors.

Required environment:
  PRIMARY_URL  Mumbai ALB base URL, for example http://ha-primary-alb-...elb.amazonaws.com
  DR_URL       Singapore ALB base URL, for example http://ha-dr-alb-...elb.amazonaws.com

Optional overrides:
  PRIMARY_REGION       default ap-south-1
  DR_REGION            default ap-southeast-1
  PRIMARY_ASG          default ha-primary-asg
  DR_ASG               default ha-dr-asg
  PRIMARY_DB           default ha-primary-postgres
  DR_DB_ID             default ha-dr-postgres
  DR_ACTIVATION_PARAM  default /multi-region-ha/dr/active
EOF
}

EVIDENCE_DIR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --evidence-dir)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "ERROR: --evidence-dir requires a directory path" >&2
        exit 1
      fi
      EVIDENCE_DIR="$2"
      shift 2
      ;;
    --evidence-dir=*)
      EVIDENCE_DIR="${1#*=}"
      if [[ -z "$EVIDENCE_DIR" ]]; then
        echo "ERROR: --evidence-dir requires a directory path" >&2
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

if [[ -z "$EVIDENCE_DIR" ]]; then
  echo "ERROR: --evidence-dir is required" >&2
  usage >&2
  exit 1
fi

if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "ERROR: python3 or python is required to write preflight.json" >&2
  exit 1
fi

PRIMARY_REGION="${PRIMARY_REGION:-ap-south-1}"
DR_REGION="${DR_REGION:-ap-southeast-1}"
PRIMARY_ASG="${PRIMARY_ASG:-ha-primary-asg}"
DR_ASG="${DR_ASG:-ha-dr-asg}"
PRIMARY_DB="${PRIMARY_DB:-ha-primary-postgres}"
DR_DB_ID="${DR_DB_ID:-ha-dr-postgres}"
DR_ACTIVATION_PARAM="${DR_ACTIVATION_PARAM:-/multi-region-ha/dr/active}"
PRIMARY_URL="${PRIMARY_URL:-}"
DR_URL="${DR_URL:-}"
PRIMARY_URL="${PRIMARY_URL%/}"
DR_URL="${DR_URL%/}"

mkdir -p "$EVIDENCE_DIR"
TMP_ROOT="${TMPDIR:-/tmp}"
# Native curl and Python on Windows need a Windows-style path when MSYS_NO_PATHCONV=1 is set.
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    if command -v cygpath >/dev/null 2>&1; then
      TMP_ROOT="$(cygpath -m "$TMP_ROOT")"
    fi
    ;;
esac
TMP_DIR="$(mktemp -d "${TMP_ROOT}/dr-a-preflight.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT
CHECKS_FILE="$TMP_DIR/checks.tsv"
: > "$CHECKS_FILE"

FAILED_CHECKS=0
CREDENTIALS_OK=0
AWS_OUT=""
AWS_ERR=""
HTTP_STATUS="000"
HTTP_ERR=""

record_check() {
  local name="$1" status="$2" detail="$3"
  detail="${detail//$'\t'/ }"
  detail="${detail//$'\r'/ }"
  detail="${detail//$'\n'/ }"
  if (( ${#detail} > 500 )); then
    detail="${detail:0:500}"
  fi
  printf '%s\t%s\t%s\n' "$name" "$status" "$detail" >> "$CHECKS_FILE"
  if [[ "$status" == "pass" ]]; then
    printf 'PASS  %-28s %s\n' "$name" "$detail"
  else
    FAILED_CHECKS=$((FAILED_CHECKS + 1))
    printf 'FAIL  %-28s %s\n' "$name" "$detail"
  fi
  return 0
}

write_preflight_json() {
  local out="$EVIDENCE_DIR/preflight.json"
  local tmp="$EVIDENCE_DIR/.preflight.json.tmp.$$"
  "$PYTHON_BIN" - "$CHECKS_FILE" "$tmp" <<'PY'
import json
import sys
from datetime import datetime, timezone

checks = []
with open(sys.argv[1], encoding="utf-8") as handle:
    for line in handle:
        line = line.rstrip("\n")
        if not line:
            continue
        name, status, detail = line.split("\t", 2)
        checks.append({"name": name, "status": status, "detail": detail})

overall = "pass" if checks and all(item["status"] == "pass" for item in checks) else "fail"
report = {
    "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    "overall": overall,
    "checks": checks,
}
with open(sys.argv[2], "w", encoding="utf-8", newline="\n") as handle:
    json.dump(report, handle, indent=2)
    handle.write("\n")
PY
  mv -f "$tmp" "$out"
}

run_aws() {
  local err_file="$TMP_DIR/aws.err"
  if AWS_OUT=$(MSYS_NO_PATHCONV=1 aws "$@" --output json 2>"$err_file"); then
    AWS_ERR=""
    return 0
  fi
  AWS_ERR=$(tr '\r\n\t' '   ' < "$err_file" 2>/dev/null || true)
  if (( ${#AWS_ERR} > 400 )); then
    AWS_ERR="${AWS_ERR:0:400}"
  fi
  return 1
}

json_get() {
  "$PYTHON_BIN" -c '
import json
import sys

try:
    value = json.load(sys.stdin)
    for part in sys.argv[1].split("."):
        if value is None:
            break
        if isinstance(value, list):
            index = int(part)
            value = value[index] if -len(value) <= index < len(value) else None
        elif isinstance(value, dict):
            value = value.get(part)
        else:
            value = None
    if value is None:
        print("")
    elif isinstance(value, bool):
        print("true" if value else "false")
    elif isinstance(value, (dict, list)):
        print(json.dumps(value, separators=(",", ":")))
    else:
        print(value)
except Exception:
    print("")
' "$1"
}

fetch_url() {
  local url="$1" body_file="$2" err_file="$TMP_DIR/curl.err"
  if HTTP_STATUS=$(curl -sS --connect-timeout 5 --max-time 20 \
      -o "$body_file" -w '%{http_code}' "$url" 2>"$err_file"); then
    HTTP_ERR=""
    return 0
  fi
  HTTP_STATUS="000"
  HTTP_ERR=$(tr '\r\n\t' '   ' < "$err_file" 2>/dev/null || true)
  if (( ${#HTTP_ERR} > 400 )); then
    HTTP_ERR="${HTTP_ERR:0:400}"
  fi
  return 1
}

url_host() {
  local rest="${1#*://}"
  rest="${rest%%/*}"
  rest="${rest%%\?*}"
  rest="${rest%%#*}"
  rest="${rest%%:*}"
  printf '%s' "$rest"
}

join_problems() {
  local IFS='; '
  printf '%s' "$*"
}

check_aws_credentials() {
  if ! run_aws sts get-caller-identity; then
    record_check "aws_credentials" "fail" "STS get-caller-identity failed: ${AWS_ERR:-no detail}"
    return 0
  fi
  local account
  account=$(printf '%s' "$AWS_OUT" | json_get "Account")
  if [[ -z "$account" || "$account" == "None" ]]; then
    record_check "aws_credentials" "fail" "STS response did not include an AWS account"
    return 0
  fi
  CREDENTIALS_OK=1
  record_check "aws_credentials" "pass" "AWS credentials accepted by STS"
  return 0
}

check_resources() {
  local name="$1" region="$2" asg="$3" db="$4" label="$5"
  if [[ "$CREDENTIALS_OK" -ne 1 ]]; then
    record_check "$name" "fail" "not run because AWS credentials were not valid"
    return 0
  fi
  if ! run_aws autoscaling describe-auto-scaling-groups \
      --region "$region" --auto-scaling-group-names "$asg"; then
    record_check "$name" "fail" "$label Auto Scaling group $asg could not be read: ${AWS_ERR:-no detail}"
    return 0
  fi
  local asg_json="$AWS_OUT" asg_name desired
  asg_name=$(printf '%s' "$asg_json" | json_get "AutoScalingGroups.0.AutoScalingGroupName")
  desired=$(printf '%s' "$asg_json" | json_get "AutoScalingGroups.0.DesiredCapacity")
  if [[ -z "$asg_name" || "$asg_name" == "None" ]]; then
    record_check "$name" "fail" "$label Auto Scaling group $asg was not found"
    return 0
  fi
  if ! run_aws rds describe-db-instances --region "$region" --db-instance-identifier "$db"; then
    record_check "$name" "fail" "$label RDS instance $db could not be read: ${AWS_ERR:-no detail}"
    return 0
  fi
  local db_status
  db_status=$(printf '%s' "$AWS_OUT" | json_get "DBInstances.0.DBInstanceStatus")
  if [[ -z "$db_status" || "$db_status" == "None" ]]; then
    record_check "$name" "fail" "$label RDS instance $db was not found"
    return 0
  fi
  record_check "$name" "pass" "ASG $asg (desired $desired) and RDS $db ($db_status) exist"
  return 0
}

check_alb_health() {
  local name="$1" region="$2" url="$3" label="$4"
  if [[ "$CREDENTIALS_OK" -ne 1 ]]; then
    record_check "$name" "fail" "not run because AWS credentials were not valid"
    return 0
  fi
  if [[ -z "$url" ]]; then
    record_check "$name" "fail" "${label} URL is not set"
    return 0
  fi
  local host
  host=$(url_host "$url")
  if [[ -z "$host" ]]; then
    record_check "$name" "fail" "${label} URL is invalid: $url"
    return 0
  fi
  if ! run_aws elbv2 describe-load-balancers --region "$region"; then
    record_check "$name" "fail" "could not list ${label} load balancers: ${AWS_ERR:-no detail}"
    return 0
  fi
  local lb_arn
  lb_arn=$(printf '%s' "$AWS_OUT" | "$PYTHON_BIN" -c '
import json
import sys

data = json.load(sys.stdin)
host = sys.argv[1]
for item in data.get("LoadBalancers", []):
    if item.get("DNSName") == host:
        print(item.get("LoadBalancerArn", ""))
        break
' "$host")
  if [[ -z "$lb_arn" ]]; then
    record_check "$name" "fail" "${label} ALB with DNS $host was not found in $region"
    return 0
  fi
  if ! run_aws elbv2 describe-target-groups --region "$region" --load-balancer-arn "$lb_arn"; then
    record_check "$name" "fail" "could not read ${label} target groups: ${AWS_ERR:-no detail}"
    return 0
  fi
  local tg_arn
  tg_arn=$(printf '%s' "$AWS_OUT" | json_get "TargetGroups.0.TargetGroupArn")
  if [[ -z "$tg_arn" || "$tg_arn" == "None" ]]; then
    record_check "$name" "fail" "${label} ALB has no target group"
    return 0
  fi
  if ! run_aws elbv2 describe-target-health --region "$region" --target-group-arn "$tg_arn"; then
    record_check "$name" "fail" "could not read ${label} target health: ${AWS_ERR:-no detail}"
    return 0
  fi
  local counts
  counts=$(printf '%s' "$AWS_OUT" | "$PYTHON_BIN" -c '
import json
import sys

data = json.load(sys.stdin)
healthy = unhealthy = other = 0
for item in data.get("TargetHealthDescriptions", []):
    state = item.get("TargetHealth", {}).get("State", "")
    if state == "healthy":
        healthy += 1
    elif state in ("unhealthy", "unused"):
        unhealthy += 1
    else:
        other += 1
print(healthy, unhealthy, other)
')
  local healthy unhealthy other
  read -r healthy unhealthy other <<< "$counts"
  if [[ "$healthy" =~ ^[0-9]+$ && "$unhealthy" =~ ^[0-9]+$ && "$other" =~ ^[0-9]+$ ]] &&
     (( healthy > 0 && unhealthy == 0 && other == 0 )); then
    record_check "$name" "pass" "${label} ALB ${host} has ${healthy} healthy target(s)"
  else
    record_check "$name" "fail" "${label} ALB ${host} is not fully healthy (healthy=${healthy:-0} unhealthy=${unhealthy:-0} other=${other:-0})"
  fi
  return 0
}

check_primary_database() {
  if [[ "$CREDENTIALS_OK" -ne 1 ]]; then
    record_check "primary_database_writable" "fail" "not run because AWS credentials were not valid"
    return 0
  fi
  local problems=()
  local status source
  if ! run_aws rds describe-db-instances --region "$PRIMARY_REGION" --db-instance-identifier "$PRIMARY_DB"; then
    problems+=("RDS $PRIMARY_DB could not be read: ${AWS_ERR:-no detail}")
  else
    status=$(printf '%s' "$AWS_OUT" | json_get "DBInstances.0.DBInstanceStatus")
    source=$(printf '%s' "$AWS_OUT" | json_get "DBInstances.0.ReadReplicaSourceDBInstanceIdentifier")
    if [[ "$status" != "available" ]]; then
      problems+=("RDS $PRIMARY_DB status is ${status:-unknown}, expected available")
    fi
    if [[ -n "$source" && "$source" != "None" && "$source" != "null" ]]; then
      problems+=("RDS $PRIMARY_DB still has a replica source")
    fi
  fi
  if [[ -z "$PRIMARY_URL" ]]; then
    problems+=("PRIMARY_URL is not set")
  else
    local body="$TMP_DIR/primary-replica.json"
    if ! fetch_url "${PRIMARY_URL}/api/replica-check" "$body"; then
      problems+=("Mumbai /api/replica-check request failed: ${HTTP_ERR:-$HTTP_STATUS}")
    elif [[ "$HTTP_STATUS" != "200" ]]; then
      problems+=("Mumbai /api/replica-check returned HTTP $HTTP_STATUS")
    else
      local region database is_replica read_only
      region=$(json_get "region" < "$body")
      database=$(json_get "database" < "$body")
      is_replica=$(json_get "is_read_replica" < "$body")
      read_only=$(json_get "read_only_mode" < "$body")
      if [[ "$region" != "$PRIMARY_REGION" ]]; then
        problems+=("Mumbai API region is ${region:-unknown}")
      fi
      if [[ "$database" != "haapp" ]]; then
        problems+=("Mumbai API database is ${database:-unknown}")
      fi
      if [[ "$is_replica" != "false" ]]; then
        problems+=("Mumbai API is_read_replica is ${is_replica:-unknown}")
      fi
      if [[ "$read_only" != "false" ]]; then
        problems+=("Mumbai API read_only_mode is ${read_only:-unknown}")
      fi
    fi
  fi
  if (( ${#problems[@]} == 0 )); then
    record_check "primary_database_writable" "pass" "RDS $PRIMARY_DB is available and the Mumbai API reports a writable non-replica database"
  else
    record_check "primary_database_writable" "fail" "$(join_problems "${problems[@]}")"
  fi
  return 0
}

check_dr_database() {
  if [[ "$CREDENTIALS_OK" -ne 1 ]]; then
    record_check "dr_database_read_replica" "fail" "not run because AWS credentials were not valid"
    return 0
  fi
  local problems=()
  local status source
  if ! run_aws rds describe-db-instances --region "$DR_REGION" --db-instance-identifier "$DR_DB_ID"; then
    problems+=("RDS $DR_DB_ID could not be read: ${AWS_ERR:-no detail}")
  else
    status=$(printf '%s' "$AWS_OUT" | json_get "DBInstances.0.DBInstanceStatus")
    source=$(printf '%s' "$AWS_OUT" | json_get "DBInstances.0.ReadReplicaSourceDBInstanceIdentifier")
    if [[ "$status" != "available" ]]; then
      problems+=("RDS $DR_DB_ID status is ${status:-unknown}, expected available")
    fi
    if [[ -z "$source" || "$source" == "None" || "$source" == "null" ]]; then
      problems+=("RDS $DR_DB_ID has no replica source")
    elif [[ "$source" != "$PRIMARY_DB" && "$source" != *"/$PRIMARY_DB" && "$source" != *":$PRIMARY_DB" ]]; then
      problems+=("RDS $DR_DB_ID replica source is not $PRIMARY_DB")
    fi
  fi
  if [[ -z "$DR_URL" ]]; then
    problems+=("DR_URL is not set")
  else
    local body="$TMP_DIR/dr-replica.json"
    if ! fetch_url "${DR_URL}/api/replica-check" "$body"; then
      problems+=("Singapore /api/replica-check request failed: ${HTTP_ERR:-$HTTP_STATUS}")
    elif [[ "$HTTP_STATUS" != "200" ]]; then
      problems+=("Singapore /api/replica-check returned HTTP $HTTP_STATUS")
    else
      local region database is_replica read_only
      region=$(json_get "region" < "$body")
      database=$(json_get "database" < "$body")
      is_replica=$(json_get "is_read_replica" < "$body")
      read_only=$(json_get "read_only_mode" < "$body")
      if [[ "$region" != "$DR_REGION" ]]; then
        problems+=("Singapore API region is ${region:-unknown}")
      fi
      if [[ "$database" != "haapp" ]]; then
        problems+=("Singapore API database is ${database:-unknown}")
      fi
      if [[ "$is_replica" != "true" ]]; then
        problems+=("Singapore API is_read_replica is ${is_replica:-unknown}")
      fi
      if [[ "$read_only" != "true" ]]; then
        problems+=("Singapore API read_only_mode is ${read_only:-unknown}")
      fi
    fi
  fi
  if (( ${#problems[@]} == 0 )); then
    record_check "dr_database_read_replica" "pass" "RDS $DR_DB_ID is an available read replica of $PRIMARY_DB and the Singapore API is read-only"
  else
    record_check "dr_database_read_replica" "fail" "$(join_problems "${problems[@]}")"
  fi
  return 0
}

check_dr_activation() {
  if [[ "$CREDENTIALS_OK" -ne 1 ]]; then
    record_check "dr_activation_disabled" "fail" "not run because AWS credentials were not valid"
    return 0
  fi
  if ! run_aws ssm get-parameter --region "$DR_REGION" --name "$DR_ACTIVATION_PARAM"; then
    record_check "dr_activation_disabled" "fail" "SSM parameter $DR_ACTIVATION_PARAM could not be read: ${AWS_ERR:-no detail}"
    return 0
  fi
  local value value_lower
  value=$(printf '%s' "$AWS_OUT" | json_get "Parameter.Value")
  value_lower=$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')
  if [[ "$value_lower" == "false" ]]; then
    record_check "dr_activation_disabled" "pass" "SSM parameter $DR_ACTIVATION_PARAM is false"
  else
    record_check "dr_activation_disabled" "fail" "SSM parameter $DR_ACTIVATION_PARAM is ${value:-missing}, expected false"
  fi
  return 0
}

check_app_endpoint() {
  local name="$1" url="$2" expected_region="$3" label="$4"
  if [[ -z "$url" ]]; then
    record_check "$name" "fail" "${label} URL is not set"
    return 0
  fi
  local problems=()
  local health_body="$TMP_DIR/${name}-health.json"
  local health_status="000"
  if ! fetch_url "${url}/health" "$health_body"; then
    problems+=("${label} /health request failed: ${HTTP_ERR:-$HTTP_STATUS}")
  else
    health_status="$HTTP_STATUS"
    if [[ "$health_status" != "200" ]]; then
      problems+=("${label} /health returned HTTP $health_status")
    else
      local health_status_value health_db health_region
      health_status_value=$(json_get "status" < "$health_body")
      health_db=$(json_get "database" < "$health_body")
      health_region=$(json_get "region" < "$health_body")
      if [[ "$health_status_value" != "healthy" ]]; then
        problems+=("${label} /health status is ${health_status_value:-unknown}")
      fi
      if [[ "$health_db" != "connected" ]]; then
        problems+=("${label} /health database is ${health_db:-unknown}")
      fi
      if [[ "$health_region" != "$expected_region" ]]; then
        problems+=("${label} /health region is ${health_region:-unknown}")
      fi
    fi
  fi
  local status_body="$TMP_DIR/${name}-status.json"
  local status_code="000"
  if ! fetch_url "${url}/api/status" "$status_body"; then
    problems+=("${label} /api/status request failed: ${HTTP_ERR:-$HTTP_STATUS}")
  else
    status_code="$HTTP_STATUS"
    if [[ "$status_code" != "200" ]]; then
      problems+=("${label} /api/status returned HTTP $status_code")
    else
      local api_db api_region
      api_db=$(json_get "database" < "$status_body")
      api_region=$(json_get "region" < "$status_body")
      if [[ "$api_db" != "connected" ]]; then
        problems+=("${label} /api/status database is ${api_db:-unknown}")
      fi
      if [[ "$api_region" != "$expected_region" ]]; then
        problems+=("${label} /api/status region is ${api_region:-unknown}")
      fi
    fi
  fi
  if (( ${#problems[@]} == 0 )); then
    record_check "$name" "pass" "${label} /health and /api/status returned 200 in $expected_region"
  else
    record_check "$name" "fail" "$(join_problems "${problems[@]}")"
  fi
  return 0
}

check_aws_credentials
check_resources "primary_resources_exist" "$PRIMARY_REGION" "$PRIMARY_ASG" "$PRIMARY_DB" "Mumbai"
check_resources "dr_resources_exist" "$DR_REGION" "$DR_ASG" "$DR_DB_ID" "Singapore"
check_alb_health "primary_alb_healthy" "$PRIMARY_REGION" "$PRIMARY_URL" "Mumbai"
check_alb_health "dr_alb_healthy" "$DR_REGION" "$DR_URL" "Singapore"
check_primary_database
check_dr_database
check_dr_activation
check_app_endpoint "primary_app_endpoint" "$PRIMARY_URL" "$PRIMARY_REGION" "Mumbai"
check_app_endpoint "dr_app_endpoint" "$DR_URL" "$DR_REGION" "Singapore"

write_preflight_json
printf '\nPreflight evidence: %s\n' "$EVIDENCE_DIR/preflight.json"

if [[ "$FAILED_CHECKS" -eq 0 ]]; then
  echo "PREFLIGHT PASSED: both regions are ready for the drill."
  exit 0
fi
echo "PREFLIGHT FAILED: ${FAILED_CHECKS} check(s) failed; no infrastructure was changed." >&2
exit 2
