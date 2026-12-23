# Multi-Region HA Infrastructure Lab

A hands-on AWS disaster-recovery lab: a Flask notes API running behind an ALB in
Mumbai (`ap-south-1`), with a warm standby in Singapore (`ap-southeast-1`) backed
by an encrypted, cross-region PostgreSQL read replica. Failover is **manual and
deliberate** — traffic never moves automatically, and failback requires explicit
reconciliation.

> **Portfolio / lab project, not production-ready.** The API has no
> authentication, runs over plain HTTP, and is intended only for short,
> controlled lab deployments.

## Current lab status

- **Application infrastructure is destroyed** and the Terraform remote state is
  an empty state (0 resources, no outputs). The KMS keys created with the last
  deployment were scheduled for deletion and should finish deleting around
  **2026-12-24**.
- The bootstrap stack is intentionally retained: the encrypted, versioned S3
  state bucket still exists so the stack can be redeployed. Bootstrap state is
  local-only (`bootstrap/terraform.tfstate`, gitignored) — back it up.
- The last measured drill was **2026-12-17 (Path A: database + application
  failover)**. See [`docs/DRILL_2026-12-17.md`](docs/DRILL_2026-12-17.md).

## Architecture

```text
                     (optional, disabled by default)
                 Route 53 failover records -- manual switch only
                              |
            +-----------------+------------------+
            |                                    |
   Mumbai ap-south-1                  Singapore ap-southeast-1
   ALB (public subnets)               ALB (public subnets)
            |                                    |
   ASG: Flask app (private)           ASG: Flask app (private, read-only
            |                          until /multi-region-ha/dr/active=true)
            |                                    |
   RDS PostgreSQL 16 Multi-AZ  --async-->  RDS PostgreSQL 16 read replica
   (private, KMS encrypted)     replication (private, KMS encrypted)
            |                                    |
   SSM DB password parameter          SSM DB password + DR activation params

   S3 remote state bucket (ap-south-1, versioned, encrypted, public access blocked)
   included in bootstrap/ stack
```

Key design choices:

- **Manual failover only.** `terraform/route53.tf` creates Route 53 health
  checks only when failover DNS is enabled, and deliberately does **not** attach
  them to the serving records. Automatic failover/failback with a promoted,
  diverged database is exactly the split-brain scenario this lab avoids.
- **Failover order is fenced**: scale Mumbai app to 0 and stop the primary
  database → promote the Singapore replica → activate DR writes via the SSM
  parameter → verify with a canary write → switch traffic manually with
  `scripts/dr/switch_traffic.sh`.
- App instances have no AWS keys. They use an instance role scoped to their
  regional SSM parameter ARNs, enforce IMDSv2, and cache the SSM-fetched DB
  password briefly (`PASSWORD_CACHE_SECONDS`, default 300s).
- `/health` checks the database connection (`SELECT 1`), not just process
  liveness, so the ALB stops routing to instances that cannot reach PostgreSQL.

## What was actually tested

| Area | Status | Notes |
|---|---|---|
| Terraform deploy / destroy in real AWS | Tested | Last full stack had 67 resources; torn down after the drill. |
| Path A failover on 2026-12-17 | Tested | 25/25 seed rows replicated; 12/12 continuous acknowledged writes replicated; 0 records lost for this **graceful, planned fence**. Promotion ~4.7 min; first acknowledged DR write ~6.4 min after last primary write / ~5.5 min after promotion started. |
| Abrupt primary failure (crash/failover) | **Not tested** | The 0-record RPO result applies to a clean fence, where the primary could be stopped after writes were acknowledged and replicated. |
| Route 53 traffic switching and failback | **Not tested** | `route53_failover.enabled = false`; no hosted zone/custom domain/TLS was configured. The script exists and has a dry-run mode but was never exercised against Route 53. |
| CloudWatch alarms | Added, **not live-tested** | Four alarms + regional SNS topics in `terraform/monitoring.tf`; added after teardown. |
| Old Dec 3 / Dec 5 drills | Historical | Archived under [`docs/archive/`](docs/archive/README.md). The Dec 5 run used an older design and showed `13m41s`-scale async replication lag; do not quote it as current architecture. |

For a truthful interview summary: **“I built and tore down a two-region AWS DR
lab, tested a graceful manual database failover with end-to-end write
verification (RPO 0 for that clean fence, ~6.4 min outage-to-write), and
deliberately did not claim production automation or abrupt-failure RPO.”**

## Repository layout

```text
bootstrap/                 One-time S3 state bucket (versioned, encrypted, lifecycle rule)
modules/networking/        VPC, public/private subnets across 2 AZs, IGW, NAT gateway
modules/application/       ALB, ASG, launch template, IAM role, security groups
terraform/                 Root stack: dual-region providers, RDS, SSM params, optional Route 53, alarms
application/               Flask app, static UI, requirements.txt (baked into instance user-data)
scripts/                   API-based seed/verify scripts and DR control scripts
results/                   Latest (2026-12-17) drill evidence, indexed in results/README.md
docs/                      Current runbook, drill report, and clearly marked archive
```

## Deploying

Prerequisites: Terraform >= 1.11, AWS CLI credentials for the target account,
and an existing state bucket created by `bootstrap/`.

1. **Bootstrap state bucket (already exists in this account).** If recreating
   from scratch, update `terraform/backend.tf` to the new bucket name and keep
   `bootstrap/terraform.tfstate` safe. The bootstrap stack now includes a
   lifecycle rule that expires non-current state versions after 30 days and
   aborts incomplete multipart uploads after 7 days; apply `bootstrap/` once to
   enable it on the existing bucket.
2. **Create a local `terraform/terraform.tfvars`** (gitignored — never commit it):

   ```hcl
   db_username = "haadmin"
   db_password = "<random 12+ character database password>"

   route53_failover = {
     enabled     = false
     zone_id     = ""
     record_name = ""
   }

   # Optional hardening / notifications:
   # alarm_email                  = "you@example.com"
   # db_backup_retention_period   = 7
   # db_deletion_protection       = true
   # db_skip_final_snapshot       = false
   ```

   The lab defaults (`skip_final_snapshot = true`, `deletion_protection = false`,
   1-day backup retention) exist to keep teardown cheap and simple. Change them
   before treating any deployment as shared or durable. The DB password is also
   stored as an encrypted SSM `SecureString` parameter by Terraform.
3. **Init, validate, plan, apply:**

   ```bash
   cd terraform
   terraform init
   terraform validate
   terraform plan
   terraform apply
   terraform output
   cd ..
   ```

4. **Seed and verify** (from the repository root, infrastructure up):

   ```bash
   export PRIMARY_URL="http://$(terraform -chdir=terraform output -raw primary_alb_dns_name)"
   export DR_URL="http://$(terraform -chdir=terraform output -raw dr_alb_dns_name)"
   python scripts/seed_primary.py --url "$PRIMARY_URL" --count 25 --out results/seed-manifest.csv
   python scripts/verify_replication.py --url "$DR_URL" --manifest results/seed-manifest.csv
   ```

5. **Destroy when done** (from `terraform/`): `terraform destroy`. If you enabled
   `db_deletion_protection`, set it back to `false` and apply first. The state
   bucket is in `bootstrap/` and is not destroyed by the root stack; delete it
   separately only when you are finished with the project.

## Failover / drill operation

- Current operator procedure: [`docs/RUNBOOK.md`](docs/RUNBOOK.md)
- Script-level details and failback: [`scripts/dr/README.md`](scripts/dr/README.md)
- Latest evidence: [`results/README.md`](results/README.md) and
  [`docs/DRILL_2026-12-17.md`](docs/DRILL_2026-12-17.md)
- Seed/verify script usage: [`scripts/README.md`](scripts/README.md)

## CI and local checks

`.github/workflows/ci.yml` runs on pushes and pull requests:

- `terraform fmt -check -recursive`
- `terraform init -backend=false && terraform validate` for `bootstrap/` and `terraform/`
- Python compile checks, `bash -n` on shell scripts, and mocked Flask unit tests
  (`python -m unittest discover -s tests -p "test_*.py"`).

None of this needs AWS credentials.

## Known limitations

- No authentication, TLS/ACM custom domain, rate limiting, or secrets rotation.
  Do not expose the API or put real data in it.
- Route 53 failover, automated failback, and abrupt-failure RPO remain untested.
- DR database is single-AZ and the DR app runs 1 instance; this is a warm
  standby, not an equal-capacity second region.
- Failover scripts assume fixed resource names (`ha-primary-postgres`,
  `ha-dr-postgres`, `ha-primary-asg`) and are manual.
- The CloudWatch alarms cover RDS CPU, DR replica lag, and ALB 5xx on both
  regions, but there is no dashboard, log aggregation, or Route 53 health-check
  alarm.
- A legacy database password from an earlier commit was rotated and removed
  from the current tree/history/state, but GitHub may still serve old cached
  commits by SHA until the repository is recreated or GitHub Support purges
  them. The old value is dead; no AWS access keys were ever exposed.
