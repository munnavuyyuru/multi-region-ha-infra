#!/usr/bin/env bash
#
# fence_primary.sh — stop the old Mumbai primary from writing.
#
# Purpose: once Singapore is promoted it becomes authoritative. The old Mumbai
# database is by then an independent writable standalone; if its application
# comes back it would accept writes into a diverging dataset (split brain).
# Fencing removes that possibility BEFORE promotion/activation.
#
# Order of operations:
#   1. Terraform removed this script from any automatic path — it is manual.
#   2. Stop the Mumbai application AC (scale to 0).
#   3. Attempt to stop the Mumbai database (it cannot accept writes while
#      stopped). If AWS refuses because read replicas are still attached,
#      the script tells you what to do instead.
#
# Rollback: see the failback procedure in docs/RUNBOOK.md and
# scripts/dr/README.md. Do NOT simply restart the Mumbai application after a
# failover — reconcile first.

set -euo pipefail

REGION="${PRIMARY_REGION:-ap-south-1}"
ASG="${PRIMARY_ASG:-ha-primary-asg}"
DB="${PRIMARY_DB:-ha-primary-postgres}"

echo "== 1/2 Stop the primary application (ASG -> 0) =="
aws autoscaling update-auto-scaling-group \
  --region "$REGION" \
  --auto-scaling-group-name "$ASG" \
  --min-size 0 \
  --desired-capacity 0
echo "ASG ${ASG} scaled to 0. Instances will drain behind the ALB."

echo "== 2/2 Stop the primary database =="
status=$(aws rds describe-db-instances \
  --region "$REGION" \
  --db-instance-identifier "$DB" \
  --query 'DBInstances[0].DBInstanceStatus' \
  --output text 2>/dev/null || echo "not-found")

echo "Current status: ${status}"

if [ "$status" = "available" ]; then
  if aws rds stop-db-instance --region "$REGION" --db-instance-identifier "$DB" 2>/tmp/fence-db.err; then
    echo "Stop requested. A stopped RDS instance retains data and cannot accept writes."
  else
    cat /tmp/fence-db.err >&2
    cat >&2 <<'EOF'

AWS refused to stop the database. The usual cause is an attached read
replica. Fence the primary another way before promotion, for example:

  a) Delete the cross-region replica's replication link after promotion
     (promote-read-replica already breaks it), then retry this script.
  b) Revoke network access — remove the primary security group's ingress
     rule that allows the application tier.
  c) Modify the master password so old clients cannot authenticate.

Record which option you used in the drill evidence.
EOF
    exit 1
  fi
else
  echo "No stop needed (status: ${status})."
fi

cat <<EOF

Primary is fenced.
  region : ${REGION}
  asg    : ${ASG} (desired 0)
  db     : ${DB} (${status})

Do not re-enable the primary until the failback reconciliation in
docs/RUNBOOK.md has been completed.
EOF
