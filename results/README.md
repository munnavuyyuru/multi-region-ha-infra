# Drill Evidence

This directory contains evidence from the failover drills, organized by UTC
drill date under `drills/YYYYMMDD/`. The drills used the current SSM
activation-gate design (`terraform/main.tf`, `scripts/dr/*`).

Automated drills write the full evidence set (`preflight.json`,
`seed-manifest.csv`, `replication-verification.json`,
`continuous-writes.jsonl`, `events.jsonl`, `final-state.json`, `report.json`)
through `scripts/drills/run_drill.sh`. The two historical manual drills below
predate that workflow, so they only contain the files listed for each date.

## 2026-12-29 automated planned-failover drill - `drills/20261229/`

The stack was redeployed from empty remote state (`75 added`) and the full
automated workflow ran with `./scripts/drills/run_drill.sh --approve
DRILL-20261229`, exiting `0`.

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
failback was performed. The stack remains deployed in the post-failover state.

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
