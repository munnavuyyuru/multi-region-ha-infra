# Drill Evidence (2026-12-17)

This directory contains the committed evidence from the 2026-12-17 Path A
failover drill. The stack has since been torn down; these files are the record.

| File | Purpose |
|---|---|
| `seed-manifest-20261217.csv` | 25 uniquely tagged baseline notes inserted through the Mumbai API, with client and server timestamps. |
| `replication-verification.json` | Check that all 25 baseline notes were visible on the Singapore read replica before promotion (`all_seed_records_replicated: true`). |
| `continuous-writes-20261217.jsonl` | 384 requests from the continuous write workload: 12 `201` acknowledged writes and 372 `503` failures after fencing. Valid JSON Lines (one request per line). |
| `drill-summary-20261217.json` | Machine-readable drill timings and counts (RTO/RPO derivation inputs, final state). |
| `drill-final-status-20261217.txt` | Final snapshot: primary DB stopped, primary ASG 0, DR DB available/ready/activated. |
| `T_PROMOTE_START.txt`, `T_PROMOTE_READY.txt`, `T_WRITE_OK.txt` | UTC timestamp markers matching the summary. |

## Notes on the continuous-writes log

The raw log originally emitted comma-separated text with unquoted commas inside
the HTTP `created_at` field and multi-line ALB 503 HTML bodies (about 75 KB for
384 requests). It was converted to JSON Lines without changing any timestamp,
status code, note ID, or `created_at` value. The `start` event records the
SHA-256 of the raw source; the `end` event records the request count and status
counts. The raw log had no explicit stop marker, so `ended_at_utc` is the last
request timestamp. The normalized log has exactly:

- `201`: 12 requests (note IDs 26–37)
- `503`: 372 requests, detail `503 Service Temporarily Unavailable (ALB-generated HTML response)`

## How the metrics were derived

- Promotion duration: `T_PROMOTE_START` (06:28:04Z) → `T_PROMOTE_READY` (06:32:46Z) ≈ 4.7 min.
- Promotion-to-write: `T_PROMOTE_START` → `T_WRITE_OK` (06:33:32Z) ≈ 5.47 min.
- Outage-to-write: last acknowledged primary write (06:27:05.940Z) → first DR write (06:33:32Z) ≈ 6.4 min.
- RPO for this run: 0 acknowledged records lost; this reflects a **graceful planned fence**, not an abrupt failure.

See [`../docs/DRILL_2026-12-17.md`](../docs/DRILL_2026-12-17.md) for caveats
and [`../docs/archive/README.md`](../docs/archive/README.md) for why older drill
files are historical.
