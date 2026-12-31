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
- Failback is never automatic. It creates a new Mumbai database from promoted
  Singapore instead of reusing the old Mumbai database. See the Failback
  section below and [`scripts/dr/README.md`](../scripts/dr/README.md).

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

## Abrupt-failure simulation (disposable lab only)

The planned procedure above fences Mumbai before promotion. To measure behaviour
when the primary becomes unexpectedly unavailable, use the abrupt-failure
simulation on a freshly deployed disposable stack only:

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
./scripts/drills/run_abrupt_drill.sh --approve "ABRUPT-${DRILL_DATE}"
```

This is a **controlled approximation**, not a real AWS regional outage:

- It runs preflight, seeds and verifies 25 baseline records, starts the
  continuous writer, records the last acknowledged write, and captures the last
  healthy Mumbai `/health` response as `T0`.
- It scales the Mumbai ASG directly to `0` to cut the application path. It does
  **not** call `fence_primary.sh` and does **not** stop the primary RDS instance
  before promotion.
- The first failed Mumbai `/health` probe is `T1`; two consecutive failed probes
  with ASG desired capacity `0` are `T2`.
- It inspects the Singapore replica state immediately before promotion (without
  waiting for replication to catch up), promotes Singapore (`T3`/`T4`), activates
  DR writes with `activate_dr.sh` (`T5`), and verifies the canary write (`T6`).
- It writes evidence to `results/drills/YYYYMMDD-abrupt/`, including
  `replica-state-before-promotion.json`, and reports RTO as `T6 - T1`, lost
  acknowledged records, and the last-acknowledged-to-latest-recovered write time
  difference. It never switches Route 53 traffic or fails back.

**Recovery and cleanup:** the old Mumbai database is stale and may be missing
acknowledged writes. Do not restart the Mumbai application or route clients to
it. Preserve the evidence, then destroy the disposable stack
(`terraform -chdir=terraform destroy`) and redeploy fresh to retry. If a run
fails partway through, keep the partial evidence folder and destroy the stack
before redeploying. Because RDS cross-region replication is asynchronous, the
measured loss applies only to that run and does not bound worst-case RPO.

## Failback

Failback is never automatic and never reuses the old Mumbai database. Start
from active, promoted Singapore on a disposable lab stack with the old Mumbai
ASG fenced and the old Mumbai database stopped. `switch_traffic.sh --to mumbai`
refuses unless Mumbai reports `is_read_replica: false` and
`read_only_mode: false`.

The supported automated procedure is:

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
./scripts/drills/run_failback_drill.sh --approve "FAILBACK-${DRILL_DATE}"
```

What it does, behind the explicit `FAILBACK-YYYYMMDD` approval token:

1. Runs read-only `failback_preflight.py` checks against active Singapore and
   the fenced old Mumbai resources.
2. Starts continuous writes against Singapore and creates a **new** Mumbai
   database (`ha-primary-postgres-failback`) as a cross-region replica of
   promoted Singapore. The old `ha-primary-postgres` database stays stopped
   and is never reused.
3. Scales the Mumbai application against the replacement replica while it is
   still read-only and confirms `POST /api/notes` is rejected with `503`.
4. Stops the writer and compares the complete notes table (note IDs, content,
   normalized `created_at`, and SHA-256 checksum) plus every acknowledged writer
   note ID. It retries while replication catches up and refuses to promote on a
   mismatch or on row counts alone.
5. Inspects the replacement replica, fences Singapore (ASG `0`, database stop
   attempted and retried after promotion), promotes the replacement Mumbai
   replica, stops the Singapore database, and sets
   `/multi-region-ha/dr/active` to `false`.
6. Waits for Mumbai `/health` and `/api/replica-check` to report a writable
   database, reconciles the promoted database against the pre-fence Singapore
   snapshot, and creates/reads back a `failback-canary-*` note.
7. Writes evidence to `results/drills/YYYYMMDD-failback/` including
   `report.json`. It never changes Route 53 traffic.

Expected final state: replacement Mumbai RDS `available` with no replica
source, old Mumbai RDS `stopped`, Mumbai ASG healthy and writable, Singapore
RDS `stopped`, Singapore ASG `0`, and `/multi-region-ha/dr/active` `false`.

Because cross-region replication is asynchronous, do not assume zero RPO for
an unplanned event. In this controlled failback the writer is stopped and the
full notes comparison must match before Singapore is fenced. The `/dr-ready`
endpoint is a Singapore DR readiness check; primary-region readiness is
verified through `/health`, `/api/replica-check`, and the canary write.

Route 53 traffic switching remains a separate explicit-approval step. If
Route 53 is enabled and verified, switch only after the failback report shows
complete evidence, then run:

```bash
./scripts/dr/switch_traffic.sh --to mumbai --approve SWITCH-TO-MUMBAI --dry-run
./scripts/dr/switch_traffic.sh --to mumbai --approve SWITCH-TO-MUMBAI
```

## Teardown

From `terraform/` run `terraform destroy`. If `db_deletion_protection` was
enabled, set it to `false` and apply first. Check that KMS keys go into
`PendingDeletion` (7-day window) and that no RDS instances, ALBs, ASGs, NAT
gateways, or SSM parameters remain. The bootstrap state bucket is separate and
retained by design.
