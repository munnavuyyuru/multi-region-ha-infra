# Drill Evidence

This directory contains the evidence from the committed failover drills. Both
drills used the current SSM activation-gate design (`terraform/main.tf`,
`scripts/dr/*`) and were followed by teardown of the root stack; the bootstrap
S3 state bucket is retained separately.

## 2026-12-25 Path A drill

| File | Purpose |
|---|---|
| `continuous-writes-20261225.jsonl` | 567 requests against Mumbai: 47 `201` acknowledged writes (note IDs 2–48), 520 `503` responses after fencing, one JSON object per line. The log has no end/stop event; the last request is at `08:13:44.253Z`. |
| `T_FENCE_20261225.txt` | UTC fence marker (`07:55:35Z`) recorded before `fence_primary.sh`. |
| `T_PROMOTE_START_20261225.txt`, `T_PROMOTE_READY_20261225.txt`, `T_WRITE_OK_20261225.txt` | UTC markers for promotion start (`08:04:56Z`), promotion ready (`08:10:08Z`), and activation completion (`08:36:25Z`). |
| `activate-dr-20261225.log` | Successful activation log: DR DB available with no replica source, activation set to `true`, canary write ID 68 created at `08:36:24Z`, and canary read-back verification. |
| `activate-dr-20261225-attempt1-pathconv-error.log` | First activation attempt at `08:21:49Z` that failed before updating SSM because Git Bash converted the leading-slash parameter name. |
| `drill-summary-20261225.json` | Machine-readable summary: 47 acknowledged / 47 replicated continuous writes, 520 `503`s, RTO/RPO derivation inputs, RPO 0 for the planned fence, final state, and evidence caveats. |
| `drill-final-status-20261225.txt` | Final snapshot recorded at `08:41:19Z`: primary ASG 0, primary DB stopped, DR DB available, activation `true`, DR read-only false, `/dr-ready` HTTP 200. |

There is **no 2026-12-25 seed manifest or replication verification file**. The
summary records `seed_baseline_collected: false`; the drill measured continuous
write replication only. All 47 acknowledged continuous writes were checked
against the promoted DR `/api/notes` endpoint (`continuous_replicated: 47`).

## 2026-12-17 Path A drill

| File | Purpose |
|---|---|
| `seed-manifest-20261217.csv` | 25 uniquely tagged baseline notes inserted through the Mumbai API, with client and server timestamps. |
| `replication-verification.json` | Check that all 25 baseline notes were visible on the Singapore read replica before promotion (`all_seed_records_replicated: true`). |
| `continuous-writes-20261217.jsonl` | Normalized JSON Lines log: 12 `201` acknowledged writes (note IDs 26–37) and 372 `503` failures after fencing, from `06:26:40.409Z` through `06:40:00.675Z`. |
| `drill-summary-20261217.json` | Machine-readable drill timings and counts (RTO/RPO derivation inputs, final state). |
| `drill-final-status-20261217.txt` | Final snapshot: primary DB stopped, primary ASG 0, DR DB available/ready/activated. |
| `T_PROMOTE_START.txt`, `T_PROMOTE_READY.txt`, `T_WRITE_OK.txt` | UTC timestamp markers matching the 2026-12-17 summary. |

The 2026-12-17 raw continuous-write log originally emitted comma-separated text
with unquoted commas inside the HTTP `created_at` field and multi-line ALB 503
HTML bodies. It was converted to JSON Lines without changing any timestamp,
status code, note ID, or `created_at` value. The `start` event records the
SHA-256 of the raw source; the `end` event records the request count and status
counts. The 2026-12-17 summary reports 0 acknowledged records lost for the
planned fence (12/12 continuous writes replicated).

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
and caveats, and [`../docs/archive/README.md`](../docs/archive/README.md) for
why the older December 3 and 5 drill files are historical only.
