#!/usr/bin/env bash
#
# activate_dr.sh — activate writes on the Singapore DR application.
#
# Run this ONLY after the Singapore RDS replica has been promoted:
#   aws rds promote-read-replica --db-instance-identifier ha-dr-postgres \
#       --region ap-southeast-1
#
# This script does NOT move traffic. Route 53 health checks are detached from
# the serving records, so activation changes application behaviour only.
# Traffic is switched separately by switch_traffic.sh, after this succeeds.
#
# Required environment:
#   DR_ALB   Singapore ALB DNS name (terraform output -raw dr_alb_dns_name)
#
# Exit codes:
#   0  DR activated and a canary write was verified end to end
#   1  preflight/readiness/write verification failed (activation rolled back)

set -euo pipefail

REGION="${DR_REGION:-ap-southeast-1}"
DB_ID="${DR_DB_ID:-ha-dr-postgres}"
PARAM="${DR_ACTIVATION_PARAM:-/multi-region-ha/dr/active}"
DR_ALB="${DR_ALB:?set DR_ALB to the Singapore ALB DNS name}"
BASE="http://${DR_ALB}"
CANARY="failover-canary-$(date -u +%Y%m%dT%H%M%SZ)"
ACTIVATION_EVENTS_FILE="${DR_ACTIVATION_EVENTS_FILE:-}"

fail() {
  echo "FAILED: $*" >&2
  exit 1
}

log_event() {
  local event="$1" detail="$2"
  [ -n "$ACTIVATION_EVENTS_FILE" ] || return 0
  printf '{"at_utc":"%s","event":"%s","detail":"%s"}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)" "$event" "$detail" >> "$ACTIVATION_EVENTS_FILE"
}

echo "== 1/5 DR database status =="
aws rds describe-db-instances \
  --region "$REGION" \
  --db-instance-identifier "$DB_ID" \
  --query 'DBInstances[0].{Status:DBInstanceStatus,ReplicaSource:ReadReplicaSourceDBInstanceIdentifier}' \
  --output table

echo "== 2/5 Activate DR writes =="
aws ssm put-parameter \
  --region "$REGION" \
  --name "$PARAM" \
  --type String \
  --value "true" \
  --overwrite >/dev/null
log_event "activation_parameter_set" "set DR activation parameter to true"
echo "Activation set to true."

echo "== 3/5 Wait for /dr-ready =="
code=""
for _ in $(seq 1 30); do
  code=$(curl -s -o /dev/null -w '%{http_code}' "${BASE}/dr-ready" || true)
  [ "$code" = "200" ] && break
  sleep 5
done

if [ "$code" != "200" ]; then
  echo "DR readiness returned HTTP ${code}:" >&2
  curl -s "${BASE}/dr-ready" >&2 || true
  echo >&2
  echo "Rolling activation back to false — the database is not writable yet." >&2
  aws ssm put-parameter --region "$REGION" --name "$PARAM" \
    --type String --value "false" --overwrite >/dev/null
  fail "DR is not ready"
fi
log_event "activation_completed" "DR activation parameter is true and /dr-ready returned HTTP 200"

echo "== 4/5 Canary write through the DR ALB =="
resp=$(curl -fsS -X POST "${BASE}/api/notes" \
  -H 'Content-Type: application/json' \
  -d "{\"content\":\"${CANARY}\"}")
echo "$resp"
log_event "dr_canary_write_created" "created canary note ${CANARY}"

echo "== 5/5 Verify the canary is readable =="
if ! curl -fsS "${BASE}/api/notes" | grep -q "$CANARY"; then
  echo "Canary not readable — rolling activation back to false." >&2
  aws ssm put-parameter --region "$REGION" --name "$PARAM" \
    --type String --value "false" --overwrite >/dev/null
  fail "canary write did not round-trip"
fi
log_event "dr_canary_readback_verified" "canary note ${CANARY} was readable through the DR ALB"

cat <<EOF

DR is activated and write-verified.
  canary : ${CANARY}
  param  : ${PARAM} = true

Traffic has NOT been switched. Next step (with explicit approval):
  switch_traffic.sh --to dr --approve SWITCH-TO-SINGAPORE
EOF
