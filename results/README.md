# Drill Evidence

This directory contains evidence from the failover drills, organized by UTC
drill date under `drills/YYYYMMDD/`. The drills used the current SSM
activation-gate design (`terraform/main.tf`, `scripts/dr/*`).

Automated planned drills write the full evidence set (`preflight.json`,
`seed-manifest.csv`, `replication-verification.json`,
`continuous-writes.jsonl`, `events.jsonl`, `final-state.json`, `report.json`)
through `scripts/drills/run_drill.sh`. Abrupt-failure drills write to
`drills/YYYYMMDD-abrupt/` through `scripts/drills/run_abrupt_drill.sh` and add
`replica-state-before-promotion.json` and `activate-dr.log`. Failback drills
write to `drills/YYYYMMDD-failback/` through
`scripts/drills/run_failback_drill.sh` and add
`reconciliation-before-promotion.json`, `reconciliation-after-promotion.json`,
`source-notes-before-fence.json`, `replica-state-before-promotion.json`, and
`failback-canary.json`. The two historical manual drills below predate that
workflow, so they only contain the files listed for each date.

## 2026-12-31 controlled failback - `drills/20261231-failback/`

The stack was deployed fresh, failed over to Singapore with
`./scripts/drills/run_drill.sh --approve DRILL-20261231` (planned failover
report in `drills/20261231/`, RTO `860.243s`, 8/8 acknowledged writes
replicated, zero lost), and then failed back with the replacement Mumbai
database `ha-primary-postgres-failback` copied from promoted Singapore. The old
Mumbai database was stopped and never reused.

- `preflight.json` - all 11 failback preflight checks passed.
- `reconciliation-before-promotion.json` / `source-notes-before-fence.json` -
  exact match: 1480/1480 notes (IDs, content, normalized timestamps, SHA-256
  `0b775baed1773d2ee174331f55f7f985b4f83a1dfe0b39b25dd119861561282e`), 465/465
  acknowledged writer notes present, 0 rejected.
- `replica-state-before-promotion.json` - replacement Mumbai replica
  `available`, source `ha-dr-postgres`, Mumbai app `is_read_replica: true`.
- `reconciliation-after-promotion.json` - promoted Mumbai notes matched the
  pre-fence snapshot exactly (1480/1480, same checksum).
- `failback-canary.json` - canary note ID `1490` created through Mumbai ALB and
  read back successfully after promotion.
- `final-state.json` - Mumbai ASG `2`, replacement RDS `available` with no
  replica source, old Mumbai RDS `stopped`; Singapore ASG `0`, RDS `stopped`,
  activation `false`.
- `report.json` - complete evidence, failback RTO `1668.901s` (`27.82 min`),
  promotion duration `284s` (`4.73 min`), 465/465 acknowledged writes recovered
  (100%), 1480 pre- and post-promotion notes matched, Route 53 not switched.

`drills/20261231-failback-attempt1/` keeps the first failed attempt: the
Singapore ASG drain loop timed out at 180s while the target group's ELB
deregistration delay is 300s. `ASG_DRAIN_TIMEOUT_SECONDS` was raised to 600.
`drills/20261231-failback-attempt2/` keeps the second attempt: replica creation,
read-only verification, exact pre-promotion reconciliation, Singapore fence and
promotion all completed in AWS, but the script timed out waiting for the
promotion check because an empty tab-separated field collapsed under Bash
`read`; `rds_state` now uses `-` placeholders for empty fields.

The final run (attempt 3) stopped at the fence wait loop even though AWS shows
the Singapore instance termination completed at `09:51:06Z`. The remaining
failback steps were executed manually on the same stack and recorded in
`events.jsonl` (including a `manual_continuation_started` marker and the actual
observed times). The report's failback RTO therefore includes the orchestrator
stall; the fence-to-canary interval from AWS/event timestamps was about 22.4
minutes. Route 53 traffic was not switched.

The stack was destroyed after evidence capture (`76 destroyed`), leaving
Terraform state empty. AWS CLI sweeps in both regions confirmed no RDS instances,
subnet groups, snapshots or `ha-*` parameter groups; no ALBs or `ha-*` target
groups; no ASGs or `ha-*` launch templates; no non-default VPCs/subnets, project
NAT gateways, EIPs, `ha-*` security groups, available ENIs or unused EBS volumes;
no `/multi-region-ha/*` SSM parameters, `ha-*` CloudWatch alarms or dashboards,
`ha-*` SNS topics, project IAM roles/instance profiles, ECR repos, Secrets
Manager secrets, Lambda functions, log groups, EBS snapshots or Route 53 hosted
zones. Only the default VPC and its IGW remain in each region. The project RDS
KMS keys (used by earlier disposable stacks and this one) are in
`PendingDeletion` scheduled for `2027-01-01` through `2027-01-07`; the account's
AWS-managed `aws/ebs` and `aws/ssm` keys are not project resources. The bootstrap
S3 state bucket `ha-project-tfstate-786778375183-5932b67b` is retained for
redeploy.

## 2026-12-30 automated abrupt-failure simulation - `drills/20261230-abrupt/`

The disposable stack was redeployed fresh, the full automated workflow ran with
`./scripts/drills/run_abrupt_drill.sh --approve ABRUPT-20261230` and exited `0`,
then the stack was destroyed (`75 destroyed`). This was a controlled
application-path failure simulation, not a real AWS regional outage.

- `preflight.json` - all 10 checks passed before any infrastructure change.
- `seed-manifest.csv` - 25 baseline records inserted through the Mumbai API.
- `replication-verification.json` - 25/25 baseline records visible on the
  Singapore read replica before failure injection.
- `replica-state-before-promotion.json` - Singapore was still a read replica
  (`is_read_replica: true`, source `ha-primary-postgres`, status `available`)
  with 35 notes visible immediately before promotion; the latest was note ID 35
  created at `06:54:45Z`.
- `continuous-writes.jsonl` - 168 requests: 10 acknowledged `201` writes and
  158 rejected `503` writes after the Mumbai ASG was scaled to `0`, with start,
  stop-file, and end events. All 10 acknowledged writes were recovered after
  promotion; RPO records lost `0`, replication completeness `100%`.
- `events.jsonl` - complete T0-T6 markers: `primary_healthy_snapshot`
  `06:54:29.676Z`, `failure_detected` `06:54:47.890Z`,
  `primary_application_unavailable` `06:54:49.440Z`, `promotion_started`
  `06:54:59.182Z`, `promotion_ready` `06:59:56.088Z`, `activation_completed`
  `07:00:08.703Z`, and canary write `created_at` `07:00:09.000Z`. The primary
  RDS instance was never stopped or fenced before promotion.
- `activate-dr.log` - successful DR activation and canary write/read-back
  (note ID 67).
- `final-state.json` - Mumbai ASG `0` and RDS still `available`; Singapore ASG
  `1`, RDS `available` with no replica source, activation `true`, `/dr-ready`
  HTTP `200`, and recovered notes `1-35` plus canary `67`.
- `report.json` - complete evidence, RTO `321.11s` (`5.35 min`, `T6 - T1`),
  promotion duration `296.906s` (`4.95 min`), `10/10` acknowledged writes
  replicated, 158 never-accepted writes, RPO records lost `0`, and
  last-acknowledged-to-latest-recovered write difference `0s`.

The zero-loss result applies only to this controlled application-path outage.
RDS cross-region replication remains asynchronous, so the result does not bound
worst-case RPO for a real AWS regional outage. No Route 53 switch or failback
was performed. The old Mumbai database was stale; the stack was destroyed after
evidence collection, and verification confirmed no RDS instances, ALBs, ASGs,
or SSM parameters remained in either region while the bootstrap S3 state bucket
was retained.

## 2026-12-29 automated planned-failover drill - `drills/20261229/`

The stack was redeployed from empty remote state (`75 added`), the full
automated workflow ran with `./scripts/drills/run_drill.sh --approve
DRILL-20261229` and exited `0`, then the stack was destroyed (`75 destroyed`).

- `preflight.json` - all 10 checks passed before any infrastructure change.
- `seed-manifest.csv` - 25 baseline records inserted through the Mumbai API.
- `replication-verification.json` - 25/25 baseline records visible on the
  Singapore read replica before failover.
- `continuous-writes.jsonl` - 330 requests: 11 acknowledged `201` writes and
  319 rejected `503` writes after fencing, with start, stop-file, and end
  events.
- `events.jsonl` - all required markers; the initial primary RDS stop was
  deferred and completed after promotion (`primary_db_stop_deferred: true`).
- `final-state.json` - Mumbai ASG `0` and RDS `stopped`; Singapore ASG `1`,
  RDS `available` with no replica source, activation `true`, `/dr-ready` HTTP
  `200`, and canary note ID `67`.
- `report.json` - complete evidence, RTO `684.188s` (`11.4 min`), promotion
  duration `285.398s` (`4.76 min`), 11/11 acknowledged writes replicated,
  319 never-accepted writes, RPO records lost `0`, and replication
  completeness `100%`.

The report's zero-loss result applies only to this graceful planned fence and
does not bound RPO for an abrupt regional failure. No Route 53 switch or
failback was performed.

`drills/20261229-attempt1/` keeps the partial evidence from the first attempt:
preflight failed before any infrastructure change because native `curl` and
Python could not resolve the POSIX temporary path while
`MSYS_NO_PATHCONV=1` was set on Windows Git Bash. `preflight.sh` now converts
that path with `cygpath`, and the rerun succeeded.

## 2026-12-27 Day 2 verification - `drills/20261227/`

- `preflight.json` - read-only preflight passed all 10 checks: AWS credentials,
  both regions' ASG and RDS resources, both ALB target groups healthy, Mumbai
  writable primary, Singapore read replica, activation parameter `false`, and
  both app endpoints responding.
- `seed-manifest.csv` - 25 baseline notes inserted through the Mumbai API
  (run ID `RTO-RPO-SEED-20261227T071426Z-679f0764`).
- `replication-verification.json` - 25/25 baseline notes visible on the
  Singapore read replica at `07:14:36Z` before any failover.

This run only verifies the Day 2 preflight, seed, and replication workflow. No
failover was executed.

## 2026-12-25 Path A drill — `drills/20261225/`

- `continuous-writes.jsonl` - 567 requests against Mumbai: 47 `201`
  acknowledged writes (note IDs 2–48) and 520 `503` responses after fencing,
  one JSON object per line. The log has no end/stop event; the last request is
  at `08:13:44.253Z`.
- `T_FENCE.txt` - UTC fence marker (`07:55:35Z`) recorded before
  `fence_primary.sh`.
- `T_PROMOTE_START.txt`, `T_PROMOTE_READY.txt`, `T_WRITE_OK.txt` - UTC markers
  for promotion start (`08:04:56Z`), promotion ready (`08:10:08Z`), and
  activation completion (`08:36:25Z`).
- `activate-dr.log` - successful activation log: DR DB available with no replica
  source, activation set to `true`, canary write ID 68 created at `08:36:24Z`,
  and canary read-back verification.
- `activate-dr-attempt1-pathconv-error.log` - first activation attempt at
  `08:21:49Z` that failed before updating SSM because Git Bash converted the
  leading-slash parameter name.
- `drill-summary.json` - machine-readable summary: 47 acknowledged / 47
  replicated continuous writes, 520 `503`s, RTO/RPO derivation inputs, RPO 0
  for the planned fence, final state, and evidence caveats.
- `drill-final-status.txt` - final snapshot recorded at `08:41:19Z`: primary
  ASG 0, primary DB stopped, DR DB available, activation `true`, DR read-only
  false, `/dr-ready` HTTP 200.

There is **no 2026-12-25 seed manifest or replication verification file**. The
summary records `seed_baseline_collected: false`; the drill measured continuous
write replication only. All 47 acknowledged continuous writes were checked
against the promoted DR `/api/notes` endpoint (`continuous_replicated: 47`).

## 2026-12-17 Path A drill — `drills/20261217/`

- `seed-manifest.csv` - 25 uniquely tagged baseline notes inserted through the
  Mumbai API, with client and server timestamps.
- `replication-verification.json` - check that all 25 baseline notes were
  visible on the Singapore read replica before promotion
  (`all_seed_records_replicated: true`).
- `continuous-writes.jsonl` - normalized JSON Lines log: 12 `201` acknowledged
  writes (note IDs 26–37) and 372 `503` failures after fencing, from
  `06:26:40.409Z` through `06:40:00.675Z`.
- `drill-summary.json` - machine-readable drill timings and counts (RTO/RPO
  derivation inputs, final state).
- `drill-final-status.txt` - final snapshot: primary DB stopped, primary ASG 0,
  DR DB available/ready/activated.
- `T_PROMOTE_START.txt`, `T_PROMOTE_READY.txt`, `T_WRITE_OK.txt` - UTC timestamp
  markers matching the 2026-12-17 summary.

The 2026-12-17 raw continuous-write log originally emitted comma-separated text
with unquoted commas inside the HTTP `created_at` field and multi-line ALB 503
HTML bodies. It was converted to JSON Lines without changing any timestamp,
status code, note ID, or `created_at` value. The `start` event records the
SHA-256 of the raw source (`continuous-writes-20261217.log`, not retained in the
repository); the `end` event records the request count and status counts. The
2026-12-17 summary reports 0 acknowledged records lost for the planned fence
(12/12 continuous writes replicated).

## How the metrics were derived

- **2026-12-25 promotion duration:** `T_PROMOTE_START` (`08:04:56Z`) →
  `T_PROMOTE_READY` (`08:10:08Z`) = 5.2 min.
- **2026-12-25 outage-to-write:** last acknowledged primary write
  (`07:55:43.619Z`) → canary `created_at` (`08:36:24Z`) = 40.67 min. This
  includes the operator retry delay after the Git Bash path-conversion error.
- **2026-12-25 RPO:** 0 acknowledged continuous records lost; this reflects a
  graceful planned fence, not an abrupt failure.
- **2026-12-17 promotion duration:** `06:28:04Z` → `06:32:46Z` ≈ 4.7 min.
- **2026-12-17 outage-to-write:** last acknowledged primary write
  (`06:27:05.940Z`) → first DR write (`06:33:32Z`) ≈ 6.4 min.
- **2026-12-17 RPO:** 0 acknowledged records lost for the planned fence.

See [`../docs/DRILL_2026-12-25.md`](../docs/DRILL_2026-12-25.md) and
[`../docs/DRILL_2026-12-17.md`](../docs/DRILL_2026-12-17.md) for full reports
and caveats. The older December 3 and 5 drill material used earlier designs and
is kept local only.
