# Archived Drill Materials

These files are kept for history only. They describe older designs and are not
instructions for the current stack.

## 2026-12-03 drill (`2026-12-03-drill.md`)

- Manual promotion/recovery exercise before the SSM activation gate.
- Explicitly did not establish final RTO (no failure-injection timestamp) or
  RPO (no replica-lag data).

## 2026-12-05 drill (`2026-12-05-drill/`)

- Used an earlier read-only DR design: operators changed Terraform variables
  (`db_read_only`) and ran an Auto Scaling instance refresh. That is superseded
  by the SSM activation parameter and `scripts/dr/` workflow.
- The report references paths under `tests/dr-drill/` and `scripts/seed_primary.sh`
  that existed at the time. Those scripts were replaced by the API-based
  `scripts/seed_primary.py` / `scripts/verify_replication.py`; the archived
  `seed_primary.sh` is not maintained and should not be run.
- **Known evidence inconsistencies in `EVIDENCE_SUMMARY.md`:** it describes
  `572 entries` of successful writes and `546 continuous writes`, but
  `drill_write_log_20261205-062845.csv` contains 586 data lines (no header):
  547 `success` rows (sequences 26–572 inclusive) plus 39 `failed` rows with
  duplicate sequence numbers and malformed timestamps (`%:` inserted). It also
  has a UTF-8 BOM. The failed rows are malformed duplicates, not additional
  successful writes, and the summary's counts do not match its own CSV.
- The archive summary also quotes an error message (`"This DR application is in
  read-only mode"`) that no longer matches current `application/app.py`.
- The drill's large async replication lag and data loss numbers belong to this
  older test/setup and must not be presented as current architecture results.

## Current material

- [`../../README.md`](../../README.md) — project overview and truthful status
- [`../RUNBOOK.md`](../RUNBOOK.md) — current controlled failover procedure
- [`../DRILL_2026-12-17.md`](../DRILL_2026-12-17.md) — current drill evidence
