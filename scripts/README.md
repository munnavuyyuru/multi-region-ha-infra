# Multi-region HA: seed and verify test data

These scripts use the existing Flask API in `application/app.py`. They do not
connect directly to private RDS endpoints and require only Python 3 (standard
library; no pip packages).

## Important

- The AWS infrastructure is currently destroyed. Deploy `terraform/` before
  running these scripts (see the root [`README.md`](../README.md)).
- These scripts insert synthetic records into the database. They do not delete
  existing notes.
- Run the seed script against the Mumbai ALB only.
- Run the verification script against the Singapore ALB while Singapore is still
  a read-only RDS replica.
- Do not run the DR promotion until verification reports every seed record
  present.
- Use the same AWS account/profile as your Terraform deployment.
- The API has no authentication and uses plain HTTP. Use it only for this
  controlled lab and never send sensitive data.

## 1. Deploy infrastructure first

In Git Bash, from the project root:

```bash
export AWS_PROFILE=ha-project
aws sso login --profile "$AWS_PROFILE"
aws sts get-caller-identity

cd terraform
terraform init
terraform plan
terraform apply
```

Review the plan before approving `terraform apply`. Omit the profile commands
if you use different AWS credentials.

The Terraform backend is S3 in `ap-south-1`. Do not delete that bucket or its
state. If Terraform says the backend bucket does not exist, stop and restore or
recreate the backend using `bootstrap/` before proceeding.

After apply, return to the repository root (`cd ..`) and keep these two DNS names:

```bash
export PRIMARY_URL="http://$(terraform -chdir=terraform output -raw primary_alb_dns_name)"
export DR_URL="http://$(terraform -chdir=terraform output -raw dr_alb_dns_name)"
```

## Automated planned-failover drill

After deployment and review, the days 1-4 workflow runs preflight, seeding,
replication checks, continuous writes, fencing, promotion, DR activation, final
state collection, and report generation in one approved command:

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
./scripts/drills/run_drill.sh --approve "DRILL-${DRILL_DATE}"
```

The approval token must match the drill date. `run_drill.sh` refuses to
overwrite an existing `results/drills/YYYYMMDD/` folder. It never switches
Route 53 traffic or fails back. See
[`drills/README.md`](drills/README.md) for environment overrides, evidence
schemas, exit codes, and failure behavior. The manual steps below remain useful
for inspecting or running individual stages.

## Automated failback drill

After a completed failover to active, promoted Singapore on the same disposable
stack, run the controlled failback workflow:

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
./scripts/drills/run_failback_drill.sh --approve "FAILBACK-${DRILL_DATE}"
```

It requires the exact approval token, refuses to overwrite
`results/drills/YYYYMMDD-failback/`, creates a new Mumbai replica from
Singapore, verifies read-only and write-blocked behavior, reconciles full note
content and checksums before and after promotion, fences and stops Singapore,
promotes Mumbai, sets DR activation to `false`, proves a canary write, and
generates `final-state.json` and `report.json`. It never switches Route 53
traffic or reuses the old Mumbai database. See
[`drills/README.md`](drills/README.md) and
[`../docs/RUNBOOK.md`](../docs/RUNBOOK.md) for full details.

## 2. Run read-only preflight checks

Before inserting any records, run the drill preflight against the deployed stack:

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
export DRILL_DIR="results/drills/${DRILL_DATE}"
mkdir -p "$DRILL_DIR"
./scripts/drills/preflight.sh --evidence-dir "$DRILL_DIR"
```

- It checks AWS credentials, both regions' ASGs and RDS instances, both ALB target groups, Mumbai writability, Singapore's read-replica state, the DR activation parameter, and both app endpoints.
- It writes `${DRILL_DIR}/preflight.json` and does not change infrastructure or data.
- It exits `2` if any check fails; do not seed records or start failover until it passes.

## 3. Seed baseline records in Mumbai

```bash
python scripts/seed_primary.py --url "$PRIMARY_URL" --count 25 \
  --out "${DRILL_DIR}/seed-manifest.csv"
```

The script checks that:

- the application reports region `ap-south-1`;
- the database is connected;
- PostgreSQL is not a read replica;
- the primary app is not in read-only mode.

It inserts 25 uniquely tagged synthetic notes and saves their run ID, content,
client timestamps, and server timestamps to the manifest. If the script stops
partway through, the successful inserts are still recorded. Do not blindly
rerun: it will create a new batch. Inspect the manifest first.

## 4. Verify all records replicated to Singapore

```bash
python scripts/verify_replication.py \
  --url "$DR_URL" \
  --manifest "${DRILL_DIR}/seed-manifest.csv" \
  --out "${DRILL_DIR}/replication-verification.json"
```

Expected output ends with `SUCCESS: all seed records are visible in Singapore.`
If records are missing, wait briefly and rerun (the script exits non-zero and
prints missing records). Do not promote the replica yet.

## 5. Optional: timestamped continuous writes for RPO

To measure RPO rather than only seed replication, run a continuous timestamped
write workload against Mumbai and keep the log:

```bash
python scripts/continuous_writes.py "$PRIMARY_URL" \
  "${DRILL_DIR}/continuous-writes.jsonl" 1800 "${DRILL_DIR}/stop-continuous"
```

It writes one JSON object per line with UTC timestamps. Each `request` event
records the HTTP status, `acknowledged` or `rejected` outcome, `note_id`,
`created_at`, `last_success_sequence`, and normalized error detail so failed
ALB or HTML responses cannot corrupt the log. Start it before the fault and
stop it by letting the duration expire, by creating the optional stop file, or
with `SIGINT`/`SIGTERM`. The writer always ends with an `end` event that
includes request, acknowledged, and rejected counts plus `last_sequence` and
`last_success_sequence`.

## 6. Preserve evidence

Keep the preflight report, manifest, verification JSON, continuous-writes log,
`events.jsonl`, `final-state.json`, `report.json`, and summary/timing files
under `results/drills/YYYYMMDD/` (planned) or
`results/drills/YYYYMMDD-abrupt/` (abrupt simulation, plus
`replica-state-before-promotion.json` and `activate-dr.log`). The automated
workflows write all of these files; the report generator exits `0` for complete
evidence and `3` when required evidence is missing. The 2026-12-17 and
2026-12-25 drill folders are indexed in
[`results/README.md`](../results/README.md). The current operator procedure is
in [`docs/RUNBOOK.md`](../docs/RUNBOOK.md).

## Notes

- ALB DNS is normally HTTP in this project's configuration; the script uses the
  URL exactly as provided.
- Do not put database passwords in these scripts or command lines. The app
  retrieves the password from SSM Parameter Store using its instance role.
- The old direct-`psql` `scripts/seed_primary.sh` / `seed_primary.ps1` scripts
  were removed because they were superseded by the API-based Python scripts.
- `scripts/dr/` contains the controlled failover scripts; see its
  [`README.md`](dr/README.md).
- `scripts/drills/` contains the automated planned-failover, abrupt-failure
  simulation, and controlled failback workflows (days 1-7 implemented:
  preflight, reliable writer, orchestrators, replica inspection, full-content
  reconciliation, metrics collectors, and report generators); see its
  [`README.md`](drills/README.md), the
  [`2026-12-29 planned evidence`](../results/drills/20261229/), and the
  [`2026-12-30 abrupt evidence`](../results/drills/20261230-abrupt/).
