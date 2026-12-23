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

## 2. Seed baseline records in Mumbai

```bash
python scripts/seed_primary.py --url "$PRIMARY_URL" --count 25 --out results/seed-manifest.csv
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

## 3. Verify all records replicated to Singapore

```bash
python scripts/verify_replication.py \
  --url "$DR_URL" \
  --manifest results/seed-manifest.csv \
  --out results/replication-verification.json
```

Expected output ends with `SUCCESS: all seed records are visible in Singapore.`
If records are missing, wait briefly and rerun (the script exits non-zero and
prints missing records). Do not promote the replica yet.

## 4. Optional: timestamped continuous writes for RPO

To measure RPO rather than only seed replication, run a continuous timestamped
write workload against Mumbai and keep the log:

```bash
python scripts/continuous_writes.py "$PRIMARY_URL" results/continuous-writes.jsonl 1800
```

It writes one JSON object per line (`event`, `seq`, `sent_at_utc`, `status`,
`note_id`, `created_at`, and normalized error `detail`), so failed ALB/HTML
responses cannot corrupt the log. Start it before the fault and stop it by
letting the duration expire or by creating the optional stop file.

## 5. Preserve evidence

Keep the manifest, verification JSON, continuous-writes log, and summary/timing
files under `results/`. The 2026-12-17 drill's dated files are indexed in
[`results/README.md`](../results/README.md). The current operator procedure is in
[`docs/RUNBOOK.md`](../docs/RUNBOOK.md).

## Notes

- ALB DNS is normally HTTP in this project's configuration; the script uses the
  URL exactly as provided.
- Do not put database passwords in these scripts or command lines. The app
  retrieves the password from SSM Parameter Store using its instance role.
- The old direct-`psql` `scripts/seed_primary.sh` / `seed_primary.ps1` scripts
  were removed because they were superseded by the API-based Python scripts.
- `scripts/dr/` contains the controlled failover scripts; see its
  [`README.md`](dr/README.md).
