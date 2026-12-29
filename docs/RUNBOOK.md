# DR Runbook — Current Design

This is the current procedure for a controlled **Path A** failover (Mumbai
primary database/application unavailable or being retired in favour of
Singapore). It matches the 2026-12-17 drill design: SSM activation parameter +
manual scripts. It is not a fully automated failover system.

> **Do not run these commands against an empty Terraform state or a stack that
> has already been failed over.** Deploy `terraform/` first, confirm outputs
> exist, and run `scripts/drills/preflight.sh` to verify both regions are in the
> expected pre-failover state.

## Design summary

- Mumbai (`ap-south-1`) is primary. Singapore (`ap-southeast-1`) runs a Flask
  application configured read-only against an async RDS read replica.
- Singapore writes stay locked until **both** the SSM parameter
  `/multi-region-ha/dr/active` is `true` **and** PostgreSQL reports
  `pg_is_in_recovery() = false` (the replica has been promoted).
- Route 53 health checks (if enabled) are **monitoring-only**. They are not
  attached to the serving records, so DNS never changes automatically. Traffic
  moves only when an operator runs `scripts/dr/switch_traffic.sh` with an
  approval token.
- Failback is never automatic. See [`scripts/dr/README.md`](../scripts/dr/README.md)
  for the failback constraints.

## Prerequisites

- Deployed stack and working `AWS_PROFILE` / credentials for the target account.
- `curl`, `aws` CLI, and (for the optional Route 53 path) a public hosted zone
  and DNS record, plus `route53_failover.enabled = true` applied in Terraform.
- IAM permissions: AWS credentials must be allowed to update the ASG,
  stop/promote RDS, read/write SSM, and (optionally) change Route 53 records.

Set common variables from the repository root (Git Bash):

```bash
export PRIMARY_ALB=$(terraform -chdir=terraform output -raw primary_alb_dns_name)
export PRIMARY_ALB_ZONE=$(terraform -chdir=terraform output -raw primary_alb_zone_id)
export DR_ALB=$(terraform -chdir=terraform output -raw dr_alb_dns_name)
export DR_ALB_ZONE=$(terraform -chdir=terraform output -raw dr_alb_zone_id)

# Only needed for switch_traffic.sh:
export ROUTE53_ZONE_ID=<public-hosted-zone-id>
export ROUTE53_RECORD=app.example.com
```

Optional script overrides: `PRIMARY_REGION`, `PRIMARY_ASG` (default
`ha-primary-asg`), `PRIMARY_DB` (default `ha-primary-postgres`), `DR_REGION`,
`DR_DB_ID` (default `ha-dr-postgres`), `DR_ACTIVATION_PARAM`
(default `/multi-region-ha/dr/active`).

## Step 0 — Baseline and write workload

Before declaring an outage, seed baseline records and run a timestamped write
workload so RPO can be measured rather than guessed. See
[`scripts/README.md`](../scripts/README.md) for the API-based seed/verify
scripts, and [`scripts/continuous_writes.py`](../scripts/continuous_writes.py)
for the JSONL continuous-write logger. Keep the seed manifest and write log.

Confirm the primary is healthy and writable:

```bash
curl -fsS "http://${PRIMARY_ALB}/api/status"
curl -fsS "http://${PRIMARY_ALB}/api/replica-check"
```

The primary should report `database: connected`, `is_read_replica: false`,
`read_only_mode: false`. Confirm Singapore is the read-only replica:

```bash
curl -fsS "http://${DR_ALB}/api/replica-check"
```

It should report `is_read_replica: true`, `read_only_mode: true`. Record the
last acknowledged primary write timestamp and start the failure clock from the
operator decision/injection time.

## Step 1 — Fence the Mumbai primary

Stop the primary application and database so Mumbai cannot accept writes into
a diverging dataset:

```bash
PRIMARY_ALB="$PRIMARY_ALB" ./scripts/dr/fence_primary.sh
```

The script scales `ha-primary-asg` to 0 and tries to stop `ha-primary-postgres`.
If AWS refuses because the replica link is still attached, the script prints
alternatives; record exactly which option was used. Do not restart Mumbai after
promotion until failback reconciliation.

## Step 2 — Promote the Singapore replica

Confirm the DR database identifier/status, then promote it:

```bash
aws rds describe-db-instances \
  --region ap-southeast-1 \
  --db-instance-identifier ha-dr-postgres \
  --query 'DBInstances[0].{Status:DBInstanceStatus,ReplicaSource:ReadReplicaSourceDBInstanceIdentifier}' \
  --output table

aws rds promote-read-replica \
  --region ap-southeast-1 \
  --db-instance-identifier ha-dr-postgres

aws rds wait db-instance-available \
  --region ap-southeast-1 \
  --db-instance-identifier ha-dr-postgres
```

Record promotion start/finish timestamps from the AWS event history or your
own UTC clock. Promotion is one-way in this lab; the old primary is not a
valid failback target without reconciliation.

## Step 3 — Activate DR writes and prove a canary write

Run only after promotion completes:

```bash
DR_ALB="$DR_ALB" ./scripts/dr/activate_dr.sh
```

This sets `/multi-region-ha/dr/active=true`, waits for `/dr-ready` to return
200, performs a canary `POST /api/notes`, and verifies it can be read back. If
any step fails it rolls the parameter back to `false`. It does **not** move
traffic.

## Step 4 — Switch traffic (only if Route 53 is configured)

If the stack was deployed with `route53_failover.enabled = false` (the default),
there is no Route 53 serving record and this step does not apply; tests must use
the ALB DNS names directly. If failover DNS is enabled:

```bash
# Dry run first — validates the preflight and prints the change batch:
./scripts/dr/switch_traffic.sh --to dr --approve SWITCH-TO-SINGAPORE --dry-run

# Submit the change:
./scripts/dr/switch_traffic.sh --to dr --approve SWITCH-TO-SINGAPORE
```

The script checks the DR activation parameter and `/dr-ready` before submitting.
Traffic switching and failback have **not** been exercised against real Route 53
in this project; treat them as untested until you do a dedicated drill.

## Step 5 — Verify and record evidence

Check through the endpoint traffic should now use (ALB DNS or the Route 53 name):

```bash
curl -fsS "http://${DR_ALB}/api/status"
curl -fsS "http://${DR_ALB}/api/replica-check"
curl -fsS "http://${DR_ALB}/api/notes"
```

Expected DR state: `database: connected`, `is_read_replica: false`,
`read_only_mode: false`. Record:

- failure-injection / fence timestamp,
- promotion start and completion timestamps,
- first successful write through the DR application,
- count of seed and continuous writes acknowledged before fencing and visible
  on DR after promotion,
- any DNS change ID,
- final primary ASG desired capacity and primary/DR DB statuses.

The 2026-12-17 example evidence lives in [`results/`](../results/README.md).

## Failback

There is no automatic failback. `switch_traffic.sh --to mumbai` refuses unless
Mumbai reports `is_read_replica: false` and `read_only_mode: false`. The
supported outline is:

1. Keep Mumbai fenced.
2. Create a **new** Mumbai database as a cross-region read replica of promoted
   Singapore (the old identifier still holds the diverged dataset).
3. Wait for replication lag to reach zero; compare row counts/checksums.
4. Reconcile anything written during the outage window.
5. Fence Singapore, promote the new Mumbai replica, and set the DR activation
   parameter back to `false`.
6. Only then switch traffic back with `--to mumbai --approve SWITCH-TO-MUMBAI`.

## Teardown

From `terraform/` run `terraform destroy`. If `db_deletion_protection` was
enabled, set it to `false` and apply first. Check that KMS keys go into
`PendingDeletion` (7-day window) and that no RDS instances, ALBs, ASGs, NAT
gateways, or SSM parameters remain. The bootstrap state bucket is separate and
retained by design.
