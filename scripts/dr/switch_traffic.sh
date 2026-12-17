#!/usr/bin/env bash
#
# switch_traffic.sh — the ONLY thing that moves user traffic between regions.
#
# Route 53 health checks in this project are monitoring-only (they are not
# attached to the serving records), so DNS never changes on its own. This
# script rewrites the failover record pair explicitly, behind an approval
# token, and never fails back automatically.
#
# Required environment (fill from `terraform output -raw ...`):
#   ROUTE53_ZONE_ID    public hosted zone ID
#   ROUTE53_RECORD     record name, e.g. app.example.com
#   PRIMARY_ALB        Mumbai ALB DNS name
#   PRIMARY_ALB_ZONE   Mumbai ALB hosted zone ID
#   DR_ALB             Singapore ALB DNS name
#   DR_ALB_ZONE        Singapore ALB hosted zone ID
#
# Usage:
#   switch_traffic.sh --to dr     --approve SWITCH-TO-SINGAPORE [--dry-run]
#   switch_traffic.sh --to mumbai --approve SWITCH-TO-MUMBAI    [--dry-run]

set -euo pipefail

TARGET=""
TOKEN=""
DRY_RUN="false"

while [ $# -gt 0 ]; do
  case "$1" in
    --to)      TARGET="${2:-}"; shift 2 ;;
    --approve) TOKEN="${2:-}";  shift 2 ;;
    --dry-run) DRY_RUN="true";  shift ;;
    -h|--help)
      sed -n '2,20p' "$0"
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

usage() {
  echo "usage: $0 --to dr|mumbai --approve <token> [--dry-run]" >&2
  exit 2
}

fail() {
  echo "REFUSING: $*" >&2
  exit 1
}

case "$TARGET" in
  dr)
    EXPECTED="SWITCH-TO-SINGAPORE"
    NEW_PRIMARY_DNS="${DR_ALB:-}"
    NEW_PRIMARY_ZONE="${DR_ALB_ZONE:-}"
    NEW_SECONDARY_DNS="${PRIMARY_ALB:-}"
    NEW_SECONDARY_ZONE="${PRIMARY_ALB_ZONE:-}"
    ;;
  mumbai)
    EXPECTED="SWITCH-TO-MUMBAI"
    NEW_PRIMARY_DNS="${PRIMARY_ALB:-}"
    NEW_PRIMARY_ZONE="${PRIMARY_ALB_ZONE:-}"
    NEW_SECONDARY_DNS="${DR_ALB:-}"
    NEW_SECONDARY_ZONE="${DR_ALB_ZONE:-}"
    ;;
  *)
    usage
    ;;
esac

# ---------------------------------------------------------------- gate 1
[ "$TOKEN" = "$EXPECTED" ] || fail "approval token must be ${EXPECTED}"

# ---------------------------------------------------------------- gate 2
: "${NEW_PRIMARY_DNS:?ALB DNS name for the new PRIMARY is not set}"
: "${NEW_PRIMARY_ZONE:?ALB hosted zone ID for the new PRIMARY is not set}"
: "${NEW_SECONDARY_DNS:?ALB DNS name for the new SECONDARY is not set}"
: "${NEW_SECONDARY_ZONE:?ALB hosted zone ID for the new SECONDARY is not set}"

ZONE_ID="${ROUTE53_ZONE_ID:?set ROUTE53_ZONE_ID to the public hosted zone ID}"
RECORD="${ROUTE53_RECORD:?set ROUTE53_RECORD to the failover record name}"

# ---------------------------------------------------------------- gate 3
# The target region must actually be serving before we point DNS at it.
echo "== Preflight: is ${TARGET} healthy? =="

if [ "$TARGET" = "dr" ]; then
  DR_REGION="${DR_REGION:-ap-southeast-1}"
  PARAM="${DR_ACTIVATION_PARAM:-/multi-region-ha/dr/active}"

  activation=$(aws ssm get-parameter --region "$DR_REGION" --name "$PARAM" \
    --query 'Parameter.Value' --output text 2>/dev/null || echo "unknown")
  [ "$activation" = "true" ] || fail "DR activation parameter is '${activation}', not 'true' — run activate_dr.sh first"

  body=$(curl -fsS "http://${DR_ALB}/dr-ready" || true)
  echo "$body"
  echo "$body" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ready"' \
    || fail "Singapore /dr-ready did not report ready"
else
  body=$(curl -fsS "http://${PRIMARY_ALB}/api/replica-check" || true)
  echo "$body"
  echo "$body" | grep -Eq '"is_read_replica"[[:space:]]*:[[:space:]]*false' \
    || fail "Mumbai database still reports as a read replica (promote it first)"
  echo "$body" | grep -Eq '"read_only_mode"[[:space:]]*:[[:space:]]*false' \
    || fail "Mumbai application still reports read-only mode"
fi

# ---------------------------------------------------------------- change set
CHANGE_BATCH=$(cat <<JSON
{
  "Comment": "Controlled manual switch to ${TARGET}",
  "Changes": [
    {
      "Action": "UPSERT",
      "ResourceRecordSet": {
        "Name": "${RECORD}",
        "Type": "A",
        "SetIdentifier": "mumbai-primary",
        "Failover": "PRIMARY",
        "AliasTarget": {
          "HostedZoneId": "${NEW_PRIMARY_ZONE}",
          "DNSName": "${NEW_PRIMARY_DNS}",
          "EvaluateTargetHealth": false
        }
      }
    },
    {
      "Action": "UPSERT",
      "ResourceRecordSet": {
        "Name": "${RECORD}",
        "Type": "A",
        "SetIdentifier": "singapore-secondary",
        "Failover": "SECONDARY",
        "AliasTarget": {
          "HostedZoneId": "${NEW_SECONDARY_ZONE}",
          "DNSName": "${NEW_SECONDARY_DNS}",
          "EvaluateTargetHealth": false
        }
      }
    }
  ]
}
JSON
)

echo
echo "== Proposed change batch =="
echo "$CHANGE_BATCH"

if [ "$DRY_RUN" = "true" ]; then
  echo
  echo "Dry run — nothing was submitted."
  exit 0
fi

echo
echo "== Submitting =="
change_id=$(aws route53 change-resource-record-sets \
  --hosted-zone-id "$ZONE_ID" \
  --change-batch "$CHANGE_BATCH" \
  --query 'ChangeInfo.Id' \
  --output text)

echo "Change submitted: ${change_id}"

aws route53 wait resource-record-sets-changed --id "$change_id" || true

aws route53 get-change --id "$change_id" \
  --query 'ChangeInfo.Status' --output text

cat <<EOF

Traffic now points at ${TARGET}.
  record: ${RECORD}
  owner : ${NEW_PRIMARY_DNS}

Verify:
  dig +short ${RECORD}
  curl -s http://${RECORD}/api/status

There is no automatic failback. Switching back requires the reverse-
replication and reconciliation steps before running this script with
--to mumbai.
EOF
