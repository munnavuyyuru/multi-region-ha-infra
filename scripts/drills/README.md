# Automated DR drill workflows (planned failover, abrupt failure, and failback)

Status: **Days 1-7 implemented**. `preflight.sh`, the reliable
`scripts/continuous_writes.py` writer, `run_drill.sh`, `run_abrupt_drill.sh`,
`run_failback_drill.sh`, `inspect_replica.py`, `collect_metrics.py`,
`collect_failback_state.py`, `verify_reconciliation.py`,
`generate_report.py`, and `generate_failback_report.py` are covered by local
mocked tests. The planned and abrupt failover workflows ran end to end against
freshly deployed disposable stacks and exited `0`; their evidence is in
`results/drills/20261229/` (planned) and `results/drills/20261230-abrupt/`
(controlled abrupt-failure simulation). The failback workflow evidence is in
`results/drills/YYYYMMDD-failback/` after a live run.

The planned and abrupt workflows each execute one failover from Mumbai
(`ap-south-1`) to Singapore (`ap-southeast-1`). The failback workflow runs from
active Singapore to a new Mumbai database and produces its own evidence
package.

They do **not**:

- switch Route 53 traffic;
- reuse the old Mumbai database after failover;
- cause or claim a real AWS regional outage;
- run against production. Use only a disposable lab stack after `terraform apply`.

## Files and responsibilities

```text
scripts/drills/
├── run_drill.sh              planned-failover orchestrator, approval, run folder, events, writer
├── run_abrupt_drill.sh       abrupt-failure simulation orchestrator (ASG cut, no primary DB stop)
├── run_failback_drill.sh     controlled failback orchestrator (new Mumbai replica, reconcile, promote)
├── preflight.sh              read-only readiness checks -> preflight.json
├── failback_preflight.py     read-only failback readiness checks -> preflight.json
├── verify_reconciliation.py  full note content and checksum comparison -> reconciliation-*.json
├── inspect_replica.py        read-only pre-promotion replica snapshot -> replica-state-before-promotion.json
├── collect_metrics.py        read-only post-failover AWS/API snapshot -> final-state.json
├── collect_failback_state.py read-only post-failback AWS/API snapshot -> final-state.json
├── generate_report.py        failover metric calculation and completeness -> report.json
├── generate_failback_report.py failback metric calculation and completeness -> report.json
└── README.md                 this design
```

Existing scripts are reused instead of copied:

- `scripts/seed_primary.py` inserts unique baseline notes in Mumbai.
- `scripts/verify_replication.py` checks those notes on the Singapore replica.
- `scripts/continuous_writes.py` sends a note every two seconds and logs every request.
- `scripts/dr/fence_primary.sh` scales Mumbai to 0 and tries to stop the primary DB.
- `scripts/dr/activate_dr.sh` sets the DR activation parameter, proves a canary write, and rolls activation back on failure.
- `scripts/drills/inspect_replica.py` inspects the Singapore RDS instance, `/api/replica-check`, and `/api/notes` immediately before promotion in the abrupt workflow.

## Evidence output

Each planned run writes to `results/drills/YYYYMMDD/` (UTC date):

```text
results/drills/YYYYMMDD/
├── preflight.json
├── seed-manifest.csv
├── replication-verification.json
├── continuous-writes.jsonl
├── events.jsonl
├── final-state.json
└── report.json
```

Each abrupt-failure run writes to `results/drills/YYYYMMDD-abrupt/`:

```text
results/drills/YYYYMMDD-abrupt/
├── preflight.json
├── seed-manifest.csv
├── replication-verification.json
├── replica-state-before-promotion.json
├── continuous-writes.jsonl
├── events.jsonl
├── activate-dr.log
├── final-state.json
└── report.json
```

Each failback run writes to `results/drills/YYYYMMDD-failback/`:

```text
results/drills/YYYYMMDD-failback/
├── preflight.json
├── continuous-writes.jsonl
├── events.jsonl
├── terraform-failback-create.log
├── terraform-failback-app.log
├── replica-state-before-promotion.json
├── source-notes-before-fence.json
├── reconciliation-before-promotion.json
├── reconciliation-after-promotion.json
├── singapore-stop-attempt.log (when present)
├── failback-canary.json
├── final-state.json
└── report.json
```

- Use one folder per UTC drill date and workflow. All orchestrators refuse to overwrite an existing folder.
- A failed run keeps its partial evidence. Archive or rename that folder before retrying.
- Never write passwords, access keys, tokens, or raw SSM values for secrets into evidence files.

## Workflow order

1. **Start the run.**
   - Require `--approve DRILL-YYYYMMDD`; without the exact approval token, change nothing.
   - Create the run folder and `events.jsonl`.
   - Export `MSYS_NO_PATHCONV=1` so Windows Git Bash does not convert leading-slash SSM parameter names.
   - Record `drill_started`.

2. **Preflight checks.**
   - Export `PRIMARY_URL` and `DR_URL`, then run `preflight.sh --evidence-dir "$DRILL_DIR"`.
   - It checks AWS credentials; Mumbai and Singapore ASGs and RDS instances exist; both ALB target groups are fully healthy; the Mumbai RDS instance is available and not a replica while Mumbai `/api/replica-check` reports writable; Singapore RDS is a read replica of the Mumbai database while Singapore `/api/replica-check` reports read-only; `/multi-region-ha/dr/active` is `false`; and `/health` plus `/api/status` return healthy responses in the expected region for both ALBs.
   - It writes `preflight.json` with `overall` set to `pass` or `fail` and exits `0` or `2`.
   - On failure: record `preflight_failed`, stop before changing infrastructure, exit `2`.
   - Preflight is read-only and needs `aws`, `curl`, and Python 3.

3. **Seed the 25-record baseline.**
   - Run `seed_primary.py` against `$PRIMARY_URL` with `--count 25` and output `seed-manifest.csv`.
   - The script creates a unique run ID. Do not blindly rerun after a partial insert; inspect the manifest first.
   - Record `baseline_seeded`.

4. **Verify replication.**
   - Run `verify_replication.py` against `$DR_URL` using the manifest and output `replication-verification.json`.
   - Retry on missing records up to `REPLICATION_MAX_ATTEMPTS` (default 6), waiting `REPLICATION_RETRY_SECONDS` (default 10) between attempts.
   - Do not continue unless all 25 records are visible in Singapore. Record `replication_verified`.

5. **Start the continuous writer.**
   - Launch `continuous_writes.py` in the background against `$PRIMARY_URL`, writing `continuous-writes.jsonl` with a stop file.
   - Wait for the `start` event and at least one `201` response before fencing.
   - Record `writer_started`.

6. **Execute failover (no DNS change).**
   - Record `fence_started`; run `fence_primary.sh`.
   - The first `fence_primary.sh` call may exit `1` because AWS refuses to stop the primary DB while the replica is attached. Confirm the ASG is `0`, record `primary_db_stop_deferred: true`, and continue only after the writer log shows rejected writes (`503`). Abort if primary writes are still accepted.
   - Record `promotion_started`; run `aws rds promote-read-replica` and wait for the DR DB to be `available`; confirm `ReadReplicaSourceDBInstanceIdentifier` is `null`; record `promotion_ready`.
   - Run `fence_primary.sh` again and require the primary DB status to be `stopped`; record `fence_rechecked`.
   - Record `activation_started`; run `activate_dr.sh` with the Singapore ALB DNS name. It sets `/multi-region-ha/dr/active` to `true`, waits for `/dr-ready` HTTP `200`, creates and reads back a canary note, and rolls activation back to `false` on failure. Record `activation_completed`.
   - Never call `switch_traffic.sh` in this workflow. Drills use ALB DNS names directly.

7. **Stop the writer and record the end event.**
   - Create the writer stop file.
   - Wait for the writer process to exit and for the `end` event to appear in `continuous-writes.jsonl`.
   - If the writer does not stop in time, send `SIGINT`/`SIGTERM`. The writer guarantees an `end` event in `finally`.
   - Record `writer_stopped` with `last_success_sequence` and request counts.

8. **Collect final state and generate the report.**
   - Run `collect_metrics.py --evidence-dir "$DRILL_DIR"` to write `final-state.json`.
   - Run `generate_report.py --evidence-dir "$DRILL_DIR"` to write `report.json`.
   - `generate_report.py` treats the workflow markers through `final_state_collected` as required and also requires `continuous-writes.jsonl` to contain `start` and `end` events, so the writer log must be flushed before report generation.
   - Record `report_generated` and `drill_completed`, then print the report path and caveats. These two markers are appended after `report.json` is written, so they are not part of the report's own marker check.

## Abrupt-failure workflow (Days 5-6)

`run_abrupt_drill.sh --approve ABRUPT-YYYYMMDD` is a controlled approximation of
unexpected primary unavailability on the disposable lab stack. It is **not** a
real AWS regional outage: only the Mumbai application path is cut, while the
Mumbai primary RDS instance is left running and is never stopped or fenced
before promotion. Cross-region replication remains asynchronous, so the result
does not bound worst-case RPO.

1. **Start the run.** Require `--approve ABRUPT-YYYYMMDD` matching the UTC drill
   date; without the exact token, change nothing. The planned `DRILL-YYYYMMDD`
   token is not accepted.
2. **Preflight, seed, and verify replication.** Reuse the planned workflow steps
   and require all 25 baseline records visible on the Singapore replica.
3. **Start the continuous writer.** Launch `scripts/continuous_writes.py`
   against Mumbai and wait for its `start` event plus a verified `201` response.
   Record `writer_started`, then `last_acknowledged_recorded` from the writer
   log.
4. **Record T0.** Probe Mumbai `/health`; a `200` response is recorded as
   `primary_healthy_snapshot` (last known healthy primary state).
5. **Inject the failure.** Record `failure_injected`, then scale the Mumbai ASG
   directly to `0` with `aws autoscaling update-auto-scaling-group`. Do not call
   `fence_primary.sh` and do not stop the primary RDS instance.
6. **Detect the failure (T1/T2).** Poll Mumbai `/health` at
   `HEALTH_POLL_SECONDS`. The first failed probe is `failure_detected` (T1); two
   consecutive failed probes plus confirmed ASG desired capacity `0` are
   `primary_application_unavailable` (T2). Time out after
   `FAILURE_DETECT_TIMEOUT_SECONDS`.
7. **Inspect the replica.** Run `inspect_replica.py` and write
   `replica-state-before-promotion.json` without waiting for replication to
   catch up or for primary DB shutdown. Record `replica_state_inspected`.
8. **Promote Singapore (T3/T4).** Record `promotion_started` (T3), run
   `aws rds promote-read-replica`, and wait for `available` with no replica
   source. Record `promotion_ready` (T4) and `primary_database_not_stopped`.
9. **Activate DR writes (T5/T6).** Record `activation_started`, run
   `activate_dr.sh` with `DR_ACTIVATION_EVENTS_FILE` pointing at `events.jsonl`,
   and capture its output in `activate-dr.log`. The script logs
   `activation_completed` (T5), creates the canary, and logs
   `dr_canary_readback_verified`; `report.json` derives T6 from the canary
   note's database `created_at`.
10. **Stop the writer, collect final state, and report.** Stop the writer,
    write `final-state.json`, generate `report.json` with the abrupt-mode
    checks, and print caveats. Never call `switch_traffic.sh`.

### Recovery and cleanup for the abrupt drill

- The old Mumbai primary is stale and may be missing acknowledged writes. Do
  not restart the Mumbai application, point clients at it, or treat it as
  current.
- After inspecting and preserving the evidence, destroy the disposable stack
  with `terraform -chdir=terraform destroy`. Redeploy fresh to retry; do not
  reuse the promoted stack.
- If a run fails partway through, keep the partial evidence folder and destroy
  the stack before redeploying.
- Route 53 traffic switching and failback remain separate manual steps with
  their own approval tokens and are not performed by this workflow.

## Failback workflow (Days 7-8)

`run_failback_drill.sh --approve FAILBACK-YYYYMMDD` runs only after a completed
failover to Singapore. Start from a freshly deployed disposable stack that has
been failed over with `run_drill.sh` (or an equivalent procedure), so Singapore
is promoted and active and the old Mumbai application is fenced and the old
Mumbai database is stopped. The old Mumbai database is never reused.

1. **Start the run.** Require `--approve FAILBACK-YYYYMMDD` matching the UTC
   drill date; without the exact token, change nothing. Create
   `results/drills/YYYYMMDD-failback/` and `events.jsonl`.
2. **Failback preflight.** Run `failback_preflight.py`. It verifies AWS
   credentials; old Mumbai ASG desired `0`; old Mumbai DB `stopped`; Singapore
   ASG active; Singapore DB promoted with no replica source; Singapore
   activation `true`; Singapore `/health`, `/api/replica-check`, and `/dr-ready`
   healthy; the new Mumbai failback DB identifier absent; and old Mumbai `/health`
   unreachable. It writes `preflight.json` and exits `2` on failure.
3. **Start continuous writes against Singapore.** Launch
   `scripts/continuous_writes.py` against `$DR_URL` and wait for its `start`
   event and a `201` response. Record `writer_started`.
4. **Create the new Mumbai replica.** Run `terraform -chdir=terraform apply`
   with `-var=failback_replica_enabled=true -var=primary_desired_capacity=0`.
   Terraform creates `ha-primary-postgres-failback` as a cross-region replica
   of promoted Singapore and keeps the Mumbai application at `0` instances.
   Wait for the failback DB to be `available` with Singapore as its replica
   source. Record `replica_provisioned`.
5. **Scale the read-only Mumbai application.** Run a second Terraform apply with
   `-var=failback_replica_enabled=true -var=primary_desired_capacity=2`. The
   Mumbai launch template now points at the new failback replica. Wait for
   `/health` `200`, `/api/replica-check` with `is_read_replica: true`, and
   `/api/notes` `200`. Prove a pre-promotion `POST /api/notes` returns `503`.
   Record `target_app_read_only_ready` and `target_pre_promotion_write_blocked`.
6. **Stop writes and reconcile the full notes table.** Stop the continuous
   writer and record `writer_stopped`. Run `verify_reconciliation.py` comparing
   Singapore `/api/notes` with Mumbai `/api/notes` and the writer log's
   acknowledged note IDs. It verifies every note ID, full content, normalized
   `created_at`, and SHA-256 checksum, and saves the pre-fence Singapore
   snapshot as `source-notes-before-fence.json`. Retry while replication catches
   up; never promote on row counts alone and never ignore a mismatch. Record
   `reconciliation_pre_promotion_verified`.
7. **Inspect the replica before promotion.** Run `inspect_replica.py` with
   `DR_REGION=$PRIMARY_REGION`, `DR_DB_ID=$FAILBACK_DB_ID`, and
   `DR_URL=$PRIMARY_URL` to write `replica-state-before-promotion.json`. Record
   `replica_state_inspected`.
8. **Fence Singapore and promote Mumbai.** Record `source_fence_started`, scale
   the Singapore ASG to `0`, wait for its instances to drain, and attempt to
   stop the Singapore database. AWS may refuse while the failback replica is
   attached; record `singapore_db_stop_deferred: true` and continue only after
   the Singapore ASG has no instances. Record `source_fenced`. Promote
   `ha-primary-postgres-failback` with `aws rds promote-read-replica`, wait for
   `available` with no replica source, then stop the Singapore database and
   wait for `stopped`. Record `promotion_started`, `promotion_ready`, and
   `source_db_stopped`.
9. **Disable DR activation and prove Mumbai writes.** Set
   `/multi-region-ha/dr/active` to `false` and confirm it. Wait for Mumbai
   `/health` `200` and `/api/replica-check` with `is_read_replica: false`.
   Record `activation_disabled` and `target_writable_verified`. Reconcile the
   promoted Mumbai notes against `source-notes-before-fence.json` and the writer
   log; record `reconciliation_post_promotion_verified`. Create and read back a
   `failback-canary-*` note through the Mumbai ALB and record
   `mumbai_canary_created` and `mumbai_canary_readback_verified`.
10. **Collect final state and report.** Run `collect_failback_state.py` and
    `generate_failback_report.py` to write `final-state.json` and `report.json`.
    Never call `switch_traffic.sh`; Route 53 traffic switching remains a
    separate explicit-approval step.

Failback exit codes: `0` complete, `2` preflight failed, `5` replica or target
application provisioning failed, `6` reconciliation or replica inspection
failed, `7` Singapore fence failed, `8` promotion, database stop, activation
disable, or Mumbai writable check failed, `9` canary failed, `10` evidence or
report failed, `1` other error.

Failback report metrics: `failback_rto_seconds` (`mumbai_canary_created` minus
`source_fence_started`), `promotion_duration_seconds`, acknowledged writes
during preparation, recovered and lost acknowledged writes, replication
completeness percentage, pre- and post-promotion note counts and SHA-256
checksums, and completeness checks for required events, writer start/end,
pre-promotion replica state, both reconciliations, and final state. Caveats
always record the disposable lab scope, async replication, single-AZ
replacement database, notes-table-only reconciliation, and that Route 53 was
not switched.

## Failure behavior

- A shell trap stops the writer, records `drill_failed`/`failback_failed` and `writer_stopped`, flushes the log, and preserves the run folder.
- No automatic rollback, failback, DNS change, repromotion, or database restart is performed.
- If failure happens after promotion, the stack may be left with DR active or the replacement Mumbai database promoted. Follow
  [`docs/RUNBOOK.md`](../../docs/RUNBOOK.md) for manual recovery and inspect the partial evidence before retrying.

## Inputs and environment

- `--date YYYYMMDD` sets the run folder name (planned) or the `YYYYMMDD-abrupt` folder prefix (abrupt). Default: current UTC date. `DRILL_DATE` is also accepted.
- `--approve DRILL-YYYYMMDD` is required for `run_drill.sh`; `--approve ABRUPT-YYYYMMDD` is required for `run_abrupt_drill.sh`. The token must match the run date.
- `PRIMARY_URL` and `DR_URL`: full base URLs. If unset, `run_drill.sh` derives them from Terraform outputs `primary_alb_dns_name` and `dr_alb_dns_name` as `http://<dns>`.
- `DR_ALB` is derived from `DR_URL` for `activate_dr.sh`.
- AWS credentials come from the normal AWS CLI environment/profile. No credentials are stored by these scripts.
- Fixed defaults (override with environment variables):
  - `PRIMARY_REGION=ap-south-1`
  - `DR_REGION=ap-southeast-1`
  - `PRIMARY_ASG=ha-primary-asg`
  - `DR_ASG=ha-dr-asg`
  - `PRIMARY_DB=ha-primary-postgres`
  - `DR_DB_ID=ha-dr-postgres`
  - `DR_ACTIVATION_PARAM=/multi-region-ha/dr/active`
  - `WRITER_DURATION_SECONDS=1800`
  - `REPLICATION_MAX_ATTEMPTS=6`
  - `REPLICATION_RETRY_SECONDS=10`
  - `WRITER_START_TIMEOUT_SECONDS=60`
  - `WRITER_STOP_TIMEOUT_SECONDS=30`
  - `FENCE_CONFIRM_TIMEOUT_SECONDS=90`
  - `PROMOTION_TIMEOUT_SECONDS=1800`
  - `PROMOTION_POLL_SECONDS=15`
  - `PRIMARY_STOP_TIMEOUT_SECONDS=1800`
  - `PRIMARY_STOP_POLL_SECONDS=15`
  - `FAILURE_DETECT_TIMEOUT_SECONDS=180` (abrupt drill only)
  - `HEALTH_POLL_SECONDS=1` (abrupt drill only)
  - `FAILBACK_DB_ID=ha-primary-postgres-failback` (failback only)
  - `PRIMARY_DESIRED_CAPACITY=2` (failback only)
  - `WRITER_DURATION_SECONDS=3600` (failback default)
  - `FAILBACK_REPLICA_TIMEOUT_SECONDS=1800`, `FAILBACK_REPLICA_POLL_SECONDS=15`, `TARGET_APP_TIMEOUT_SECONDS=900`, `TARGET_WRITABLE_TIMEOUT_SECONDS=600`, `CATCHUP_MAX_ATTEMPTS=30`, `CATCHUP_RETRY_SECONDS=10`, `ASG_DRAIN_TIMEOUT_SECONDS=600`, `DB_STOP_TIMEOUT_SECONDS=1800`, `DB_STOP_POLL_SECONDS=15` (failback only)

## Evidence formats

- `preflight.json`: `generated_at_utc`, `overall` (`pass`/`fail`), and a `checks` list with `name`, `status`, and `detail`.
- `events.jsonl`: one JSON object per line with `at_utc`, `event`, and optional `status`, `detail`, and metric fields. Planned required pre-report events: `drill_started`, `preflight_passed`, `baseline_seeded`, `replication_verified`, `writer_started`, `fence_started`, `promotion_started`, `promotion_ready`, `fence_rechecked`, `activation_started`, `activation_completed`, `writer_stopped`, `final_state_collected`. Abrupt required pre-report events: `drill_started`, `preflight_passed`, `baseline_seeded`, `replication_verified`, `writer_started`, `last_acknowledged_recorded`, `primary_healthy_snapshot`, `failure_injected`, `failure_detected`, `primary_application_unavailable`, `replica_state_inspected`, `promotion_started`, `promotion_ready`, `activation_started`, `activation_completed`, `dr_canary_readback_verified`, `writer_stopped`, `final_state_collected`. `run_drill.sh` also records `primary_db_stop_deferred` when the first primary DB stop is refused; `run_abrupt_drill.sh` records `primary_database_not_stopped`; both append `report_generated` and `drill_completed` after `report.json` is written (or `drill_failed` on failure).
- `continuous-writes.jsonl`: one JSON object per line with `start`, `request`, `stop_file_seen`, `signal_received`, and `end` events. Each `request` has `seq`, `sent_at_utc`, `completed_at_utc`, `status`, `outcome` (`acknowledged` or `rejected`), `note_id`, `created_at`, `last_success_sequence`, optional `error_type`, and `detail`. The `end` event has `ended_at_utc`, `completed_at_utc`, `reason` (`duration_expired`, `stop_file`, `signal`, or `error`), `requests`, `last_sequence`, `acknowledged`, `rejected`, `last_success_sequence`, and optional `error`; `try/finally` guarantees it is written.
- `final-state.json`: `collected_at_utc`, `primary_region`, `dr_region`, `mumbai` (`region`, `asg_name`, `asg_desired_capacity`, `asg_instances`, `db_identifier`, `db_status`, `db_replica_source`), `singapore` (`region`, `asg_name`, `asg_desired_capacity`, `asg_instances`, `db_identifier`, `db_status`, `db_replica_source`, `activation_parameter`, `activation_value`, `dr_ready_http_status`, `dr_ready_body`, `dr_ready_error`, `replica_check_http_status`, `replica_check_body`, `replica_check_error`, `notes_http_status`, `recovered_note_ids`, `notes_error`), and `latest_failover_canary` (`id`, `content`, `created_at`) or `null`.
- `report.json`: `drill_date`, `generated_at_utc`, `mode` (`"planned_failover"` or `"abrupt_failure_simulation"`), `test_conditions`, `metrics`, `evidence_completeness` (`complete`, `checks`, `missing`), `timeline_utc`, and `caveats`. Abrupt reports also include `timestamps` (`t0_last_known_healthy_primary_state_utc` through `t6_first_successful_dr_canary_write_utc`) and `test_conditions.replica_state_before_promotion`. Metric keys: `rto_seconds`, `rto_minutes`, `rpo_seconds`, `rpo_records_lost`, `promotion_duration_seconds`, `promotion_duration_minutes`, `failed_requests_total`, `failed_requests_by_status`, `acknowledged_writes`, `acknowledged_writes_replicated`, `acknowledged_writes_lost`, `never_accepted_writes`, `replication_completeness_percent`, `first_dr_write_utc`, `last_acknowledged_primary_write_utc`, `latest_recovered_acknowledged_write_utc`, `last_acknowledged_to_first_dr_write_seconds`, `last_acknowledged_to_first_dr_write_minutes`, `last_acknowledged_to_latest_recovered_write_seconds`, `last_acknowledged_to_latest_recovered_write_minutes`, `lost_acknowledged_note_ids`, and `lost_acknowledged_sequences`. `test_conditions` records regions, URLs, resource names, fence method or failure injection method, whether the primary DB was stopped/deferred, simulation scope and recovery/cleanup guidance for abrupt mode, Route 53/failback/abrupt-failure flags, seed run IDs, writer settings and end reason, promotion and canary timestamps, and final AWS/API state.
- `replica-state-before-promotion.json` (abrupt and failback modes): `inspected_at_utc`, `dr_region`, `dr_db_id`, `db` (`identifier`, `status`, `replica_source`, `availability_zone`, `latest_restorable_time`), `replica_check`, and `notes` (`note_count`, `note_ids`, `latest_note`). In failback mode these fields describe the replacement Mumbai replica and Mumbai application.
- `reconciliation-before-promotion.json` and `reconciliation-after-promotion.json` (failback): `checked_at_utc`, `match`, `source` and `target` (`kind`, `location`, `note_count`, `checksum_sha256`), `missing_in_target`, `extra_in_target`, `content_mismatches`, `writer_log` (`present`, `end_present`, `acknowledged_count`, `rejected_count`, `acknowledged_missing_in_target`). The post-promotion file uses `source-notes-before-fence.json` as its source.
- `final-state.json` (failback): `collected_at_utc`, `primary_region`, `dr_region`, `mumbai` (`region`, `asg_name`, `asg_desired_capacity`, `asg_instances`, `old_db_identifier`, `old_db_status`, `db_identifier`, `db_status`, `db_replica_source`, `db_multi_az`, `db_endpoint`, `health_*`, `replica_check_*`, `notes_http_status`, `note_ids`, `notes_error`), `singapore` (`region`, `asg_name`, `asg_desired_capacity`, `asg_instances`, `db_identifier`, `db_status`, `db_replica_source`, `activation_parameter`, `activation_value`), and `latest_failback_canary`.
- `report.json` (failback): `drill_date`, `generated_at_utc`, `mode: "failback"`, `test_conditions`, `timestamps`, `metrics`, `evidence_completeness`, and `caveats`.

All timestamps use UTC ISO 8601 with milliseconds, for example `2026-12-27T08:00:00.000Z`.

## Metric definitions

- **Acknowledged write:** a writer `request` event with HTTP `201` and a `note_id`.
- **Failed request:** any writer `request` event with status other than `201` (including `503`, network errors, and timeouts). Report a `by_status` count as well as the total.
- **Replicated acknowledged write:** an acknowledged note ID also present in the DR `/api/notes` list after promotion.
- **Lost acknowledged writes (RPO records):** acknowledged writes minus replicated acknowledged writes.
- **First successful DR write (`T6`):** `created_at` of the verified `failover-canary-*` note from `activate_dr.sh`.
- **Promotion duration:** `promotion_ready` minus `promotion_started`.
- **Planned RTO (outage start to first DR write):** `T6` minus `fence_started`. Also report last acknowledged Mumbai write (`created_at`) to `T6` for comparison with earlier drill reports.
- **Abrupt RTO:** `T6` minus `T1` (`failure_detected`); `T0` is the last healthy primary `/health` snapshot, `T1` the first failed `/health` probe, `T2` two consecutive failed probes with ASG desired capacity `0`, `T3` `promotion_started`, `T4` `promotion_ready`, `T5` `activation_completed`, and `T6` the first successful DR canary write.
- **RPO time window:** when writes are lost, `last_acknowledged_primary_write` minus `latest_recovered_acknowledged_write`; `0` seconds when no acknowledged writes are lost. Both report `last_acknowledged_to_latest_recovered_write_seconds` and the RPO record count.
- **Evidence completeness:** planned mode checks the 25-row seed manifest, replication report with `all_seed_records_replicated: true` and 25/25 records, writer log with `start` and `end` events, required `events.jsonl` markers, and `final-state.json`. Abrupt mode adds `replica-state-before-promotion.json` and uses the abrupt marker set. Missing evidence sets `complete: false` and is listed as a caveat, never hidden.

A zero-loss result in planned mode measures only that graceful planned fence. Abrupt mode measures one controlled application-path failure simulation; because RDS cross-region replication is asynchronous, neither result proves a worst-case RPO bound for a real AWS regional outage.

## Exit codes

- `run_drill.sh`: `0` success, `2` preflight failed, `3` baseline/replication not verified, `4` failover/activation failed, `1` other error.
- `run_abrupt_drill.sh`: same exit codes and paths as `run_drill.sh`, writing to `results/drills/YYYYMMDD-abrupt/`.
- `preflight.sh`: `0` all checks pass, `2` one or more checks failed, `1` unexpected error.
- `inspect_replica.py`: `0` snapshot written, `1` collection error.
- `collect_metrics.py`: `0` snapshot written, `1` collection error.
- `generate_report.py`: `0` report written and complete, `3` report written with missing evidence, `1` cannot read evidence.
- `run_failback_drill.sh`: `0` success, `2` preflight failed, `5` replica or target app failed, `6` reconciliation failed, `7` Singapore fence failed, `8` promotion/activation/Mumbai writable failed, `9` canary failed, `10` evidence/report failed, `1` other error.
- `verify_reconciliation.py`: `0` exact match, `2` mismatch or missing acknowledged write, `1` request or input error.
- `failback_preflight.py`: `0` all checks pass, `2` one or more checks failed, `1` unexpected error.
- `collect_failback_state.py`: `0` snapshot written, `1` collection error.
- `generate_failback_report.py`: `0` report written and complete, `3` report written with missing evidence, `1` cannot read evidence.

## Build schedule

- **Day 1 (done):** directory layout, workflow design, safe placeholder scripts.
- **Day 2 (done):** implemented `preflight.sh` and `preflight.json` output; preflight, 25-record seeding, and replication verification were live-verified on 2026-12-27 (evidence in `results/drills/20261227/`).
- **Day 3 (done):** hardened `scripts/continuous_writes.py` with `try/finally` end events, SIGINT/SIGTERM handling, exception logging, acknowledged/rejected outcomes and counts, `completed_at_utc`, and `last_success_sequence`.
- **Day 4 (done):** implemented `collect_metrics.py`, `generate_report.py`, and `run_drill.sh` with mocked unit tests and a mocked end-to-end shell flow. Live-verified on 2026-12-29 (`results/drills/20261229/`): 25/25 seed records replicated, 11 acknowledged and 319 rejected writer requests, 11/11 acknowledged writes recovered, RTO `684.188s`, promotion `285.398s`, completeness `100%`, exit `0`. The run exposed and fixed a Windows Git Bash temporary-path bug in `preflight.sh` when `MSYS_NO_PATHCONV=1` is set.
- **Days 5-6 (done):** implemented `run_abrupt_drill.sh`, `inspect_replica.py`, abrupt-mode report generation, optional activation event logging in `activate_dr.sh`, and mocked tests. Live-verified on 2026-12-30 (`results/drills/20261230-abrupt/`), including the complete T0-T6 timeline, RTO/RPO comparison, and recovery/cleanup caveats.
- **Day 7 (done):** added Terraform failback variables and the replacement Mumbai replica (`ha-primary-postgres-failback`), plus `run_failback_drill.sh`, `failback_preflight.py`, `verify_reconciliation.py`, `collect_failback_state.py`, `generate_failback_report.py`, mocked tests, and runbook documentation. The replacement database is always copied from promoted Singapore; the old Mumbai database stays stopped and is never reused.
- **Day 8 (done):** live failback ran on 2026-12-31 after a planned failover (`results/drills/20261231-failback/`): replacement replica, read-only/write-block verification, exact 1480/1480 reconciliation before and after promotion, Singapore fence/stop, activation `false`, Mumbai writable, canary ID `1490`, complete `report.json`, then `terraform destroy` and AWS CLI cleanup verification. Two earlier attempts (`20261231-failback-attempt1/`, `20261231-failback-attempt2/`) exposed the ELB deregistration delay timeout and an empty-tab-field parsing bug; the final run's fence loop timed out despite the ASG draining, so the remaining steps were completed manually and recorded in that run's `events.jsonl`.
