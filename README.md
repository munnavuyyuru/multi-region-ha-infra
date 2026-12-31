# Multi-Region AWS Disaster Recovery Lab

[![CI](https://github.com/munnavuyyuru/multi-region-ha-infra/actions/workflows/ci.yml/badge.svg)](https://github.com/munnavuyyuru/multi-region-ha-infra/actions/workflows/ci.yml)

- A Terraform and AWS disaster recovery (DR) lab built for learning.
- It runs a Flask notes app in Mumbai (`ap-south-1`) and a warm standby in Singapore (`ap-southeast-1`).
- Singapore uses an encrypted cross-region Amazon RDS PostgreSQL read replica.
- Failover and failback are manual and scripted with explicit approval tokens and safety checks. There is no automatic failover or failback.
- The stack was redeployed from empty state on 29 Dec 2026 for live automated planned-failover and abrupt-failure drills, and again on 31 Dec 2026 for a live controlled failback drill; each stack was destroyed after evidence capture. The bootstrap S3 state bucket is kept for redeploy.
- This is not production infrastructure. Drill evidence is in [`results/`](results/README.md), including the automated [`2026-12-29 report`](results/drills/20261229/report.json), the [`2026-12-30 abrupt report`](results/drills/20261230-abrupt/report.json), and the [`2026-12-31 failback report`](results/drills/20261231-failback/report.json), plus historical reports in [`docs/`](docs/DRILL_2026-12-25.md).

## Contents

- [Project Overview](#project-overview)
- [Problem Statement](#problem-statement)
- [Key Features](#key-features)
- [Technologies Used](#technologies-used)
- [Architecture Overview](#architecture-overview)
- [How the Project Works](#how-the-project-works)
- [Project Structure](#project-structure)
- [Configuration](#configuration)
- [Prerequisites](#prerequisites)
- [Setup and Installation](#setup-and-installation)
- [Deployment](#deployment)
- [Database Replication](#database-replication)
- [Failover and Failback](#failover-and-failback)
- [Testing and Verification](#testing-and-verification)
- [Results and Evidence](#results-and-evidence)
- [Troubleshooting](#troubleshooting)
- [Challenges and Learnings](#challenges-and-learnings)
- [Limitations](#limitations)
- [Future Improvements](#future-improvements)
- [Cleanup and Resource Destruction](#cleanup-and-resource-destruction)

## Project Overview

- **Mumbai (primary):** receives all writes and runs the main app and database.
- **Singapore (DR):** runs the same app against a read replica and serves reads.
- **Write lock:** Singapore rejects writes until the replica is promoted and DR writes are activated.
- **Traffic:** Route 53 failover is optional and disabled by default. Drills use the ALB DNS names directly.
- **Status:** redeployed from empty state and live-tested with the automated drill on 29 Dec 2026, then destroyed after evidence capture.

## Problem Statement

- If one AWS region fails, a single-region app loses both its servers and database.
- A read replica alone does not solve this. An operator must stop the old primary, promote the replica, prevent two databases accepting writes, and prove writes work.
- This project adds a warm standby app, two DR write locks, manual failover scripts, and evidence logging.

## Key Features

- Two-region Terraform stack for Mumbai and Singapore.
- Public Application Load Balancers (ALBs) only; EC2 and RDS stay in private subnets.
- Flask notes UI and API with database-aware `/health` checks.
- DB password stored in AWS Systems Manager (SSM) Parameter Store as a `SecureString`.
- EC2 reads the password through an IAM role. No AWS keys are stored on instances.
- DR writes require two conditions:
  - SSM parameter `/multi-region-ha/dr/active` is `true`.
  - PostgreSQL reports `pg_is_in_recovery() = false` (the replica is promoted).
- Route 53 health checks are monitoring-only. DNS changes only when an operator runs the switch script.
- Scripts for seed data, replication checks, continuous-write logs, fencing, and DR activation.
- Automated planned-failover, controlled abrupt-failure, and controlled failback drill orchestration with evidence collection and RTO/RPO report generation, gated by explicit approval tokens.
- Failback creates a **new** Mumbai database (`ha-primary-postgres-failback`) as a replica of promoted Singapore, verifies exact notes content and checksum before and after promotion, fences Singapore, and never reuses the stale old Mumbai database.
- CloudWatch alarms and SNS topics are created, but were not live-tested.
- GitHub Actions CI checks Terraform, Python, and shell scripts without AWS credentials.

## Technologies Used

- **Cloud:** AWS
- **Networking:** VPC, public and private subnets, internet gateway, NAT gateway
- **Compute:** EC2, launch templates, Auto Scaling groups
- **Load balancing:** Application Load Balancer (ALB), target groups
- **Database:** Amazon RDS for PostgreSQL 16, Multi-AZ primary, cross-region read replica
- **Security:** IAM role and instance profile, IMDSv2, KMS, SSM Parameter Store
- **State and monitoring:** S3 remote state, CloudWatch alarms, SNS topics
- **Optional DNS:** Route 53 health checks and failover records
- **Infrastructure as Code:** Terraform `>= 1.11.0`, AWS provider `~> 6.0`, Random provider `~> 3.0`
- **Application:** Python, Flask, Flask-CORS, `psycopg2-binary`, `boto3`
- **Scripts and tools:** Python 3 standard library, Bash, AWS CLI v2, `curl`
- **CI:** GitHub Actions
- **OS on EC2:** Amazon Linux 2023, app managed by `systemd`

There are no Dockerfiles, Kubernetes manifests, Ansible playbooks, or Jenkins pipelines.

## Architecture Overview

```mermaid
flowchart LR
    User["Browser or API client"]

    subgraph Mumbai["Mumbai primary - ap-south-1"]
        ALB1["ALB :80"] --> ASG1["ASG, desired 2<br/>Flask app"]
        ASG1 -->|"reads and writes"| DB1[("RDS PostgreSQL 16<br/>Multi-AZ primary")]
        ASG1 -.->|"IAM role reads password"| SSM1["SSM Parameter Store"]
    end

    subgraph Singapore["Singapore DR - ap-southeast-1"]
        ALB2["ALB :80"] --> ASG2["ASG, desired 1<br/>Flask app"]
        ASG2 -->|"reads only until activated"| DB2[("RDS PostgreSQL 16<br/>read replica")]
        ASG2 -.->|"IAM role reads parameters"| SSM2["SSM: password + DR flag"]
    end

    User -->|"optional Route 53 or ALB DNS"| ALB1
    User -.->|"ALB DNS during failover"| ALB2
    DB1 -->|"asynchronous replication"| DB2
```

- **Mumbai network:** VPC `10.0.0.0/16`, public subnets `10.0.1.0/24` and `10.0.2.0/24`, private subnets `10.0.11.0/24` and `10.0.12.0/24`.
- **Singapore network:** VPC `10.1.0.0/16`, public subnets `10.1.1.0/24` and `10.1.2.0/24`, private subnets `10.1.11.0/24` and `10.1.12.0/24`.
- **Primary database:** `ha-primary-postgres`, PostgreSQL 16, `db.t3.micro`, Multi-AZ, writable.
- **Replica database:** `ha-dr-postgres`, PostgreSQL 16, `db.t3.micro`, single-AZ read replica.
- **Database settings:** 20 GB gp3 storage, 30 GB max, KMS encrypted, port `5432`, database `haapp`, user `haadmin`.
- **App capacity:** Mumbai desired 2 (max 3), Singapore desired 1 (max 3).
- **Optional Route 53:** disabled by default and not tested live.

## How the Project Works

1. A user request goes to an ALB. The ALB forwards it to a healthy EC2 instance on port `5000`.
2. On first boot, user data installs Python packages, the Flask app, and the static UI, then starts the `flaskapp` service.
3. The app reads the DB password from SSM with its IAM role and connects over TLS (`sslmode=require`). The password is cached for 300 seconds.
4. Mumbai writes notes to the `notes` table. RDS copies changes to Singapore asynchronously.
5. `/health` runs `SELECT 1`, so the ALB stops sending traffic to an instance with a broken DB connection.
6. Singapore returns `403` for writes when DR is not activated, and `503` while the database is still a replica.
7. `/dr-ready` returns `200` only when DR activation is on and PostgreSQL is writable.

### API Endpoints

- `GET /` - notes web UI.
- `GET /health` - database health check; returns `200` or `503`.
- `GET /api/status` - app status, region, and database state.
- `GET /api/notes` - list notes, newest first.
- `POST /api/notes` - create a note from `{"content": "..."}`.
- `GET /api/notes/<id>` - get one note, or `404`.
- `GET /api/replica-check` - returns `is_read_replica`, `read_only_mode`, region, and database.
- `GET /dr-ready` - returns `200` only when DR is activated and writable.

`POST /api/notes` returns `201` on success, `400` for bad input, `403` when DR is off, and `503` if the database is a replica or unavailable.

### Monitoring

- Two SNS topics, one per region.
- Four CloudWatch alarms: `ha-primary-db-cpu-high`, `ha-primary-alb-5xx-high`, `ha-dr-db-replica-lag-high`, `ha-dr-alb-5xx-high`.
- Set `alarm_email` to subscribe an email address, then confirm the AWS email.
- Alarm triggering and email delivery were not tested during the drill.

## Project Structure

```text
.
├── application/            Flask API, static UI, requirements.txt
├── bootstrap/              Terraform for encrypted S3 state bucket
├── docs/                   Runbook, drill reports, screenshots
├── results/                Evidence index and dated drill folders
├── scripts/                Seed/verify/write scripts and DR tooling
│   ├── dr/                 fence_primary.sh, activate_dr.sh, switch_traffic.sh
│   └── drills/             preflight.sh, run_drill.sh, run_abrupt_drill.sh, run_failback_drill.sh, failback_preflight.py, verify_reconciliation.py, inspect_replica.py, collect_metrics.py, collect_failback_state.py, generate_report.py, generate_failback_report.py
├── terraform/              Root stack for both regions
│   └── modules/
│       ├── application/    ALB, ASG, IAM role, launch template
│       └── networking/     VPC, subnets, internet gateway, NAT gateway
├── tests/                  59 mocked unit tests
├── .github/workflows/ci.yml
└── README.md
```

- Operator steps: [`docs/RUNBOOK.md`](docs/RUNBOOK.md).
- Evidence index: [`results/README.md`](results/README.md).
- Script usage: [`scripts/README.md`](scripts/README.md), [`scripts/dr/README.md`](scripts/dr/README.md), and [`scripts/drills/README.md`](scripts/drills/README.md).
- Automated drill report: [`results/drills/20261229/report.json`](results/drills/20261229/report.json).
- Historical manual drill report: [`docs/DRILL_2026-12-25.md`](docs/DRILL_2026-12-25.md).

## Configuration

Terraform variables are set in `terraform/terraform.tfvars` (gitignored) or with `-var`:

- `db_username` - default `haadmin`.
- `db_password` - required, minimum 12 characters.
- `db_backup_retention_period` - default `1`, valid 0 to 35 days.
- `db_deletion_protection` - default `false`.
- `db_skip_final_snapshot` - default `true`.
- `db_final_snapshot_identifier` - default `ha-primary-postgres-final-snapshot`.
- `route53_failover` - default `enabled = false`, plus zone ID and record name.
- `alarm_email` - default empty; optional SNS email subscription.
- `primary_desired_capacity` - default `2`; Mumbai ASG desired/minimum (0 to 3). Failback uses `0` while creating the replica, then `2` for the read-only target app.
- `failback_replica_enabled` - default `false`; creates the replacement Mumbai replica and points the Mumbai app at its endpoint.
- `failback_replica_identifier` - default `ha-primary-postgres-failback`.

Fixed settings:

- SSM password parameter: `/multi-region-ha/database/password` in both regions.
- DR activation parameter: `/multi-region-ha/dr/active` in Singapore, default `false`.
- Terraform state: encrypted S3 bucket in `ap-south-1`, key `multi-region-ha/dev/terraform.tfstate`.
- State locking: `use_lockfile = true`.
- App env vars: `APP_REGION`, `DB_HOST`, `DB_NAME`, `DB_USER`, `DB_PORT`, `DB_PASSWORD_PARAMETER`, `SSM_REGION`, `DB_READ_ONLY`, `DR_ACTIVATION_PARAMETER`, optional `PASSWORD_CACHE_SECONDS` (default `300`).
- Mumbai uses `DB_READ_ONLY=false`; Singapore uses `true`.
- Script env vars: `PRIMARY_URL`, `DR_URL`, `PRIMARY_ALB`, `PRIMARY_ALB_ZONE`, `DR_ALB`, `DR_ALB_ZONE`, `ROUTE53_ZONE_ID`, `ROUTE53_RECORD`.
- Optional script overrides: `PRIMARY_REGION`, `PRIMARY_ASG`, `PRIMARY_DB`, `DR_REGION`, `DR_DB_ID`, `DR_ACTIVATION_PARAM`.

Never commit `terraform.tfvars`, state files, plan files, or database passwords.

## Prerequisites

- AWS account and credentials for EC2, Auto Scaling, ELB, RDS, KMS, SSM, IAM, S3, CloudWatch, SNS, and optionally Route 53.
- Terraform `>= 1.11.0`. CI uses `1.15.8`.
- AWS CLI v2.
- Python 3 with `pip`.
- `curl` and Bash. On Windows, use Git Bash.
- Optional public Route 53 hosted zone only if enabling Route 53 failover.
- The lab creates billable EC2, NAT gateway, ALB, RDS, and KMS resources.

**Windows Git Bash note:** Git Bash changes arguments starting with `/` into Windows paths before `aws.exe` runs. Before using SSM parameter names, run:

```bash
export MSYS_NO_PATHCONV=1
```

PowerShell does not do this conversion.

## Setup and Installation

### 1. Clone and Check Tools

```bash
git clone https://github.com/munnavuyyuru/multi-region-ha-infra.git
cd multi-region-ha-infra
terraform version
aws --version
python --version
aws sts get-caller-identity
```

- Make sure `aws sts get-caller-identity` shows the correct AWS account.

### 2. Install Python Dependencies

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r application/requirements.txt
```

- On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`.
- Helper scripts only need the Python standard library.

### 3. Create the Terraform State Bucket

Run once per AWS account.

```bash
cd bootstrap
terraform init
terraform plan
terraform apply
terraform output state_bucket_name
cd ..
```

- For a new account, put the output bucket name in `terraform/backend.tf`.
- Keep `bootstrap/terraform.tfstate` safe. It is local and gitignored.
- The bucket is versioned, encrypted, and blocks public access.

### 4. Create `terraform/terraform.tfvars`

```hcl
db_username = "haadmin"
db_password = "<generate-a-random-password-at-least-12-characters>"

route53_failover = {
  enabled     = false
  zone_id     = ""
  record_name = ""
}

# Optional:
# alarm_email = "you@example.com"
# db_backup_retention_period = 7
# db_deletion_protection     = true
# db_skip_final_snapshot     = false
```

## Deployment

### Terraform Deployment

```bash
terraform -chdir=terraform init
terraform -chdir=terraform validate
terraform -chdir=terraform plan -out=lab.tfplan
terraform -chdir=terraform apply -input=false lab.tfplan
rm -f terraform/lab.tfplan
```

- Review the plan before applying.
- The 25 Dec 2026 deployment from empty state created 75 resources.
- Export the ALB addresses for later commands:

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
export DRILL_DIR="results/drills/${DRILL_DATE}"
mkdir -p "$DRILL_DIR"
export PRIMARY_ALB="$(terraform -chdir=terraform output -raw primary_alb_dns_name)"
export DR_ALB="$(terraform -chdir=terraform output -raw dr_alb_dns_name)"
export PRIMARY_URL="http://${PRIMARY_ALB}"
export DR_URL="http://${DR_ALB}"
```

- View all outputs with `terraform -chdir=terraform output`.
- First boot takes a few minutes while user data installs packages and starts the app.

### Application Deployment

- No separate deployment command is needed.
- The launch template embeds `application/app.py` and `application/static/index.html`.
- EC2 user data installs the files and starts `flaskapp` with `systemd`.
- Wait until both ALB target groups are healthy, then smoke-test:

```bash
curl -fsS "http://${PRIMARY_ALB}/api/status"
curl -fsS "http://${PRIMARY_ALB}/api/replica-check"
curl -fsS "http://${DR_ALB}/api/status"
curl -fsS "http://${DR_ALB}/api/replica-check"
```

- Mumbai should show `database: connected`, region `ap-south-1`, `is_read_replica: false`, `read_only_mode: false`.
- Singapore should show region `ap-southeast-1`, `is_read_replica: true`, `read_only_mode: true`.
- Open `http://${PRIMARY_ALB}/` and `http://${DR_ALB}/` for the notes UI.
- Confirm DR blocks writes before activation:

```bash
curl -i -X POST "http://${DR_ALB}/api/notes" \
  -H "Content-Type: application/json" \
  -d '{"content":"blocked DR write test"}'
```

- Expected: `HTTP/1.1 403 Forbidden` and `{"error":"DR application is not activated for writes"}`.

### CI/CD Pipeline

- GitHub Actions is **Continuous Integration (CI) only**. There is no automatic deployment.
- The workflow is in [`.github/workflows/ci.yml`](.github/workflows/ci.yml).
- It runs on pushes to `main` and pull requests.
- It has read-only repository permissions and no AWS credentials.
- **terraform job:** `terraform fmt -check -recursive`, then `terraform init -backend=false` and `terraform validate` for `bootstrap/` and `terraform/`.
- **python job:** installs requirements, runs `python -m compileall -q application scripts tests`, runs the 59 unit tests, and checks `bash -n scripts/dr/*.sh scripts/drills/*.sh`.
- CI does not run `terraform plan/apply`, log in to AWS, or run a drill.
- Deployment and failover are manual.
- These checks passed locally before the 25 Dec commit.

## Database Replication

- Mumbai has a Multi-AZ PostgreSQL primary.
- Singapore has a single-AZ cross-region read replica.
- Replication is asynchronous.
- Each region has its own KMS key and SSM SecureString password parameter.
- RDS is private and not publicly accessible.
- The DR app stays read-only until the replica is promoted and DR writes are activated.
- Failback creates a **new** Mumbai replica from promoted Singapore instead of restarting the old Mumbai database, which may be stale or diverged. The replacement database is verified against the source before promotion and again after promotion.
- Zero data loss depends on when the primary is cut off. The measured zero-loss results came from controlled drills (a graceful planned fence, an application-path failure simulation, and a failback that stopped writes and required exact reconciliation before promotion), not a real AWS regional outage.

## Failover and Failback

Run commands from the repo root in Bash after exporting the variables from [Terraform Deployment](#terraform-deployment). Full operator details are in [`docs/RUNBOOK.md`](docs/RUNBOOK.md).

### Manual Failover (Path A)

1. **Create baseline evidence and start the writer.**
   - See [Testing and Verification](#testing-and-verification).
   - Keep the continuous writer running in a second terminal.

2. **Fence Mumbai.**

   ```bash
   date -u +%Y-%m-%dT%H:%M:%SZ | tee "${DRILL_DIR}/T_FENCE.txt"
   ./scripts/dr/fence_primary.sh
   ```

   - The script sets `ha-primary-asg` desired and minimum to `0`.
   - It also tries to stop `ha-primary-postgres`.
   - AWS may refuse to stop RDS while the replica is attached.
   - The ASG at `0` already stops app writes.
   - Wait for `503` responses in the continuous log, then promote.

3. **Promote Singapore.** Promotion is one-way in this lab.

   ```bash
   date -u +%Y-%m-%dT%H:%M:%SZ | tee "${DRILL_DIR}/T_PROMOTE_START.txt"
   aws rds promote-read-replica --region ap-southeast-1 --db-instance-identifier ha-dr-postgres
   aws rds wait db-instance-available --region ap-southeast-1 --db-instance-identifier ha-dr-postgres
   date -u +%Y-%m-%dT%H:%M:%SZ | tee "${DRILL_DIR}/T_PROMOTE_READY.txt"
   ```

   - Confirm the replica link is gone:

   ```bash
   aws rds describe-db-instances --region ap-southeast-1 --db-instance-identifier ha-dr-postgres \
     --query 'DBInstances[0].{Status:DBInstanceStatus,ReplicaSource:ReadReplicaSourceDBInstanceIdentifier}' \
     --output json
   ```

   - Expected: `Status: available`, `ReplicaSource: null`.

4. **Stop the old Mumbai database.**

   ```bash
   ./scripts/dr/fence_primary.sh
   aws rds describe-db-instances --region ap-south-1 --db-instance-identifier ha-primary-postgres \
     --query 'DBInstances[0].DBInstanceStatus' --output text
   ```

   - Expected: `stopped`.
   - Do not restart Mumbai before failback reconciliation.

5. **Activate DR writes and prove a write.**

   ```bash
   export MSYS_NO_PATHCONV=1
   set -o pipefail
   DR_ALB="$DR_ALB" ./scripts/dr/activate_dr.sh 2>&1 | tee "${DRILL_DIR}/activate-dr.log"
   date -u +%Y-%m-%dT%H:%M:%SZ | tee "${DRILL_DIR}/T_WRITE_OK.txt"
   ```

   - `MSYS_NO_PATHCONV=1` is required on Windows Git Bash.
   - The script checks the DR database and sets `/multi-region-ha/dr/active` to `true`.
   - It waits for `/dr-ready` HTTP `200`.
   - It creates a canary note and reads it back.
   - If any step fails, it restores the parameter to `false`.
   - It does not change DNS.

6. **Stop the writer and verify final state.**
   - In the second terminal:

   ```bash
   touch "results/drills/${DRILL_DATE}/stop-continuous"
   ```

   - In the first terminal:

   ```bash
   curl -fsS "http://${DR_ALB}/dr-ready"
   curl -fsS "http://${DR_ALB}/api/replica-check"
   aws autoscaling describe-auto-scaling-groups --region ap-south-1 \
     --auto-scaling-group-names ha-primary-asg \
     --query 'AutoScalingGroups[0].{Desired:DesiredCapacity,Instances:Instances[].InstanceId}' \
     --output json
   aws rds describe-db-instances --region ap-south-1 --db-instance-identifier ha-primary-postgres \
     --query 'DBInstances[0].DBInstanceStatus' --output text
   aws rds describe-db-instances --region ap-southeast-1 --db-instance-identifier ha-dr-postgres \
     --query 'DBInstances[0].DBInstanceStatus' --output text
   aws ssm get-parameter --region ap-southeast-1 --name /multi-region-ha/dr/active \
     --query 'Parameter.Value' --output text
   ```

   - Expected `/dr-ready`: `{"database":"writable","region":"ap-southeast-1","status":"ready"}`.
   - Expected replica check: `is_read_replica: false`, `read_only_mode: false`.
   - Expected SSM value: `true`.

7. **Optional Route 53 switch.**
   - Use only if deployed with `route53_failover.enabled = true` and a real public hosted zone.
   - This path has not been tested against live Route 53.

   ```bash
   export PRIMARY_ALB_ZONE="$(terraform -chdir=terraform output -raw primary_alb_zone_id)"
   export DR_ALB_ZONE="$(terraform -chdir=terraform output -raw dr_alb_zone_id)"
   export ROUTE53_ZONE_ID="<public-hosted-zone-id>"
   export ROUTE53_RECORD="app.example.com"
   ./scripts/dr/switch_traffic.sh --to dr --approve SWITCH-TO-SINGAPORE --dry-run
   ./scripts/dr/switch_traffic.sh --to dr --approve SWITCH-TO-SINGAPORE
   ```

   - Without Route 53, use the ALB DNS names directly.

### Controlled Failback (Days 7-8)

- Failback is never automatic and never reuses the old Mumbai database.
- Start from active, promoted Singapore on a disposable lab stack with the old Mumbai application fenced and old Mumbai database stopped.
- One command runs preflight, continuous writes against Singapore, creates a **new** Mumbai replica `ha-primary-postgres-failback`, starts the read-only Mumbai application against it, stops writes, reconciles full note content and SHA-256 checksums before promotion, fences Singapore, promotes the replacement Mumbai database, stops Singapore, sets DR activation to `false`, verifies Mumbai writability and the pre/post reconciliation, creates and reads back a failback canary, collects final state, and writes the report.
- The workflow refuses to overwrite an existing evidence folder and never changes Route 53 traffic.

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
./scripts/drills/run_failback_drill.sh --approve "FAILBACK-${DRILL_DATE}"
```

- Evidence is written to `results/drills/${DRILL_DATE}-failback/`: `preflight.json`, `continuous-writes.jsonl`, `events.jsonl`, Terraform logs, `replica-state-before-promotion.json`, `source-notes-before-fence.json`, `reconciliation-before-promotion.json`, `reconciliation-after-promotion.json`, `failback-canary.json`, `final-state.json`, and `report.json`.
- The report records failback RTO, promotion duration, acknowledged writes recovered or lost, checksum matches, final state, and caveats. Because replication is asynchronous, no zero-RPO guarantee is made for unplanned events; this drill stops writes and requires exact reconciliation before fencing Singapore.
- Route 53 switching remains a separate explicit-approval step: only after the report is complete, run `./scripts/dr/switch_traffic.sh --to mumbai --approve SWITCH-TO-MUMBAI --dry-run`, then without `--dry-run`.

## Testing and Verification

### Local Checks

```bash
python -m compileall -q application scripts tests
python -m unittest discover -s tests -p "test_*.py" -v
bash -n scripts/dr/*.sh scripts/drills/*.sh
terraform fmt -check -recursive
terraform -chdir=terraform validate
```

- The 59 mocked tests cover health checks, JSON errors, replica write rejection, DR activation rejection, note creation, SSM password caching, continuous writer evidence handling, pre-promotion replica inspection, final-state collection, planned and abrupt report calculation and completeness checks, failback preflight safe/unsafe state checks, full note content/checksum reconciliation, failback report completeness and metrics, and drill approval/date validation.
- The tests do not need AWS credentials. The automated drill scripts have also been validated by live end-to-end `run_drill.sh` and `run_abrupt_drill.sh` runs against disposable stacks; evidence is in [`results/drills/20261229/`](results/drills/20261229/) and [`results/drills/20261230-abrupt/`](results/drills/20261230-abrupt/).

### Preflight Checks

- Run after deployment and before seeding any baseline records.
- The script is read-only and does not change AWS, SSM, DNS, or database records.
- It checks AWS credentials, both regions' ASGs and RDS instances, both ALBs, Mumbai writability, Singapore's replica state, the DR activation parameter, and both app endpoints.
- It writes `results/drills/YYYYMMDD/preflight.json` and exits `2` if any check fails.

```bash
./scripts/drills/preflight.sh --evidence-dir "results/drills/${DRILL_DATE}"
```

### Baseline Seed and Replication Check

- Run after preflight passes and before failover.
- These scripts use the public ALB API, not RDS directly.

```bash
python scripts/seed_primary.py --url "$PRIMARY_URL" --count 25 \
  --out "results/drills/${DRILL_DATE}/seed-manifest.csv"

python scripts/verify_replication.py --url "$DR_URL" \
  --manifest "results/drills/${DRILL_DATE}/seed-manifest.csv" \
  --out "results/drills/${DRILL_DATE}/replication-verification.json"
```

- `seed_primary.py` checks that it is talking to Mumbai (`ap-south-1`, connected, not a replica, not read-only).
- It inserts 25 uniquely tagged notes. Do not blindly rerun after a partial run.
- `verify_replication.py` checks that Singapore is read-only and every seed note is visible.
- It exits with status 2 if notes are missing. Wait and retry.
- Do not promote until it prints:

```text
SUCCESS: all seed records are visible in Singapore.
```

### Continuous Write Workload

- Run in a second terminal.
- It sends a note every two seconds and logs each request and response as JSON Lines.
- It stops when the duration expires, the stop file appears, or it receives `SIGINT`/`SIGTERM`.
- Every exit path writes a final `end` event.

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
export PRIMARY_ALB="$(terraform -chdir=terraform output -raw primary_alb_dns_name)"
mkdir -p "results/drills/${DRILL_DATE}"
python scripts/continuous_writes.py \
  "http://${PRIMARY_ALB}" "results/drills/${DRILL_DATE}/continuous-writes.jsonl" \
  1800 "results/drills/${DRILL_DATE}/stop-continuous"
```

- Each request line includes `seq`, `sent_at_utc`, `completed_at_utc`, `status`, `outcome` (`acknowledged` or `rejected`), `note_id`, `created_at`, `last_success_sequence`, and normalized `detail`.
- The `end` line includes `ended_at_utc`, `completed_at_utc`, `reason`, `requests`, `last_sequence`, `acknowledged`, `rejected`, and `last_success_sequence`.
- Create the stop file during failover so the log ends with `stop_file_seen` and `end` events; interrupted runs also end with `end`.

### Automated Planned-Failover Drill

- Prerequisite: a deployed disposable stack, valid AWS credentials, and explicit operator approval.
- One command runs preflight, 25-record baseline seeding, replication verification, the continuous writer, Mumbai fencing, Singapore promotion, DR activation, final-state collection, and report generation.
- The script refuses to overwrite an existing evidence folder and never switches Route 53 traffic or fails back.

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
./scripts/drills/run_drill.sh --approve "DRILL-${DRILL_DATE}"
```

- `PRIMARY_URL` and `DR_URL` are optional; when unset, the script derives them from Terraform outputs.
- Output files in `results/drills/${DRILL_DATE}/`: `preflight.json`, `seed-manifest.csv`, `replication-verification.json`, `continuous-writes.jsonl`, `events.jsonl`, `final-state.json`, and `report.json`.
- The report records RTO, RPO records and seconds, promotion duration, failed requests by status, acknowledged versus never-accepted writes, replication completeness, test conditions, and caveats.
- Exit codes: `0` complete, `2` preflight failed, `3` baseline or replication not verified, `4` failover or activation failed, `1` other error.
- Details and schemas: [`scripts/drills/README.md`](scripts/drills/README.md).

### Automated Abrupt-Failure Simulation (Days 5-6)

- This is a controlled application-path failure on a disposable lab stack, not a real AWS regional outage.
- It cuts the Mumbai application path by scaling the ASG directly to `0`, leaves the primary RDS instance running, inspects the Singapore replica, promotes it without waiting for graceful primary shutdown, activates DR writes, and verifies a canary write.
- It records T0 (last healthy primary), T1 (failure detected), T2 (primary application unavailable), T3 (promotion started), T4 (promotion completed), T5 (activation completed), and T6 (first successful DR canary write). RTO is `T6 - T1`; RPO compares acknowledged writes with recovered Singapore records and reports the time difference between the last acknowledged and latest recovered write.

```bash
export DRILL_DATE="$(date -u +%Y%m%d)"
./scripts/drills/run_abrupt_drill.sh --approve "ABRUPT-${DRILL_DATE}"
```

- Evidence is written to `results/drills/${DRILL_DATE}-abrupt/` and adds `replica-state-before-promotion.json` to the standard evidence set.
- It never stops or fences the primary database before promotion, switches Route 53 traffic, or fails back. The old Mumbai database is stale; preserve evidence, then destroy the disposable stack and redeploy fresh to retry.
- Because RDS cross-region replication is asynchronous, measured loss applies only to the run and does not bound worst-case RPO.

## Results and Evidence

### 30 Dec 2026 Automated Abrupt-Failure Simulation

- **Scope:** controlled application-path failure on a freshly deployed disposable stack, not a real AWS regional outage.
- **Command:** `./scripts/drills/run_abrupt_drill.sh --approve ABRUPT-20261230`, exit `0`.
- **Preflight:** all 10 checks passed before any infrastructure change.
- **Baseline:** 25 records seeded in Mumbai; 25/25 visible on the Singapore replica before failure injection.
- **Failure injection:** Mumbai ASG scaled directly to `0`; the primary RDS instance was not stopped or fenced before promotion.
- **Replica state before promotion:** Singapore was still a read replica (`is_read_replica: true`, source `ha-primary-postgres`, status `available`) with 35 notes visible; latest note ID 35 created at `06:54:45Z`.
- **Continuous workload:** 168 requests total: 10 acknowledged `201` writes and 158 rejected `503` writes after the ASG was cut.
- **Replication:** 10/10 acknowledged writes recovered after promotion; 0 acknowledged writes lost; 158 rejected writes were never accepted by the primary.
- **Timeline (UTC):** T0 `06:54:29.676Z`, T1 `06:54:47.890Z`, T2 `06:54:49.440Z`, T3 `06:54:59.182Z`, T4 `06:59:56.088Z`, T5 `07:00:08.703Z`, T6 `07:00:09.000Z`.
- **Promotion:** T3 to T4, `296.906s` (`4.95 min`).
- **RTO:** `321.11s` (`5.35 min`), `T6 - T1`.
- **RPO:** `0` acknowledged records lost and `0s` last-acknowledged-to-latest-recovered difference for this controlled run only; replication completeness `100%`.
- **Final state:** Mumbai ASG `0` and RDS `available`; Singapore ASG `1`, RDS `available` with no replica source, activation `true`, `/dr-ready` HTTP `200`, canary note ID `67`.
- **Evidence:** [`results/drills/20261230-abrupt/`](results/drills/20261230-abrupt/) with complete `report.json`, `events.jsonl`, `replica-state-before-promotion.json`, `activate-dr.log`, `final-state.json`, writer log, seed manifest, replication verification, and preflight report.
- **Route 53 / failback:** not switched or performed.
- **Cleanup:** stack destroyed (`75 destroyed`); no RDS instances, ALBs, ASGs, or SSM parameters remained in either region, and the bootstrap S3 state bucket was retained.
- **Caveat:** asynchronous replication means this zero-loss run does not bound worst-case RPO for a real AWS regional outage.

### 29 Dec 2026 Automated Planned-Failover Drill

- **Deployment:** fresh stack from empty remote state, `75 added, 0 changed, 0 destroyed`.
- **Command:** `./scripts/drills/run_drill.sh --approve DRILL-20261229`, exit `0`.
- **Preflight:** all 10 checks passed before any infrastructure change.
- **Baseline:** 25 records seeded in Mumbai; 25/25 visible on the Singapore replica before failover.
- **Continuous workload:** 330 requests total: 11 acknowledged `201` writes and 319 rejected `503` writes after fencing.
- **Replication:** 11/11 acknowledged writes recovered after promotion; 0 acknowledged writes lost; 319 rejected writes were never accepted by the primary.
- **Promotion:** `07:28:26.118Z` to `07:33:11.516Z`, `285.398s` (`4.76 min`).
- **RTO:** `684.188s` (`11.4 min`) from fence start at `07:28:00.812Z` to first DR write at `07:39:25.000Z`.
- **RPO:** `0` acknowledged records and `0` seconds for this graceful planned fence only; replication completeness `100%`.
- **Fencing:** Mumbai ASG scaled to `0`; the first primary RDS stop was refused while the replica was attached, then completed after promotion.
- **Final state:** Mumbai ASG `0` and RDS `stopped`; Singapore ASG `1`, RDS `available` with no replica source, activation `true`, `/dr-ready` HTTP `200`, canary note ID `67`.
- **Evidence:** [`results/drills/20261229/`](results/drills/20261229/) with complete `report.json`, `events.jsonl`, `final-state.json`, writer log, seed manifest, replication verification, and preflight report.
- **Route 53 / failback:** not switched or performed; abrupt failure was not part of this planned run.
- **First attempt:** failed at preflight before any infrastructure change because of a Windows Git Bash temporary-path issue with `MSYS_NO_PATHCONV=1`; fixed in `preflight.sh` using `cygpath`, and partial evidence is kept in [`results/drills/20261229-attempt1/`](results/drills/20261229-attempt1/).

### 25 Dec 2026 Drill (Path A)

- **Deployment:** started from empty remote state and created 75 resources.
- **Continuous workload:** 567 requests total.
- **Accepted writes:** 47 notes from Mumbai, IDs 2 to 48.
- **Rejected writes:** 520 requests returned `503` after fencing.
- **Workload window:** `07:54:07.374Z` to `08:13:44.253Z`.
- **End marker:** none. The last request timestamp is used as the end.
- **Seed baseline:** not collected in this run.
- **Replication:** all 47 accepted continuous writes were visible on promoted DR.
- **Last accepted Mumbai write:** `2026-12-25T07:55:43.619Z`.
- **First `503`:** `2026-12-25T07:55:45.697Z`.
- **Promotion:** `08:04:56Z` to `08:10:08Z`, about 5.2 minutes.
- **First DR canary write:** `2026-12-25T08:36:24Z`, note ID 68, read back successfully.
- **Last Mumbai write to first DR write:** 40.67 minutes, including operator retry delay.
- **Lost acknowledged records:** 0, for this graceful planned fence only.
- **Final state:** primary ASG `0`, primary DB `stopped`, DR DB `available`, DR `read_only=false`, activation `true`, `/dr-ready` HTTP `200`.
- **Route 53:** not enabled or tested.

Important points:

- **The first activation attempt failed.** At `08:21:49Z`, Git Bash converted `/multi-region-ha/dr/active` into a Windows path. The error is saved in [`results/drills/20261225/activate-dr-attempt1-pathconv-error.log`](results/drills/20261225/activate-dr-attempt1-pathconv-error.log). Retrying with `MSYS_NO_PATHCONV=1` succeeded. The 40.67-minute value includes this delay.
- **RPO zero applies only to this planned fence.** Mumbai was fenced after accepted writes had replicated. Abrupt regional failure was not tested.
- **No seed baseline was saved.** Only continuous writes were checked for replication.
- **The continuous log has no `end` event.** The writer window closed before the stop file was created.
- **Monitoring was not live-tested.** CloudWatch alarms and SNS delivery were not triggered during the drill.

### Earlier 17 Dec 2026 Drill

- 25/25 seed notes replicated.
- 12 continuous writes accepted and 12/12 replicated.
- 372 requests returned `503` after fencing.
- Promotion took about 4.7 minutes.
- Last Mumbai write to first DR write took about 6.4 minutes.
- RPO was 0 for that planned fence.
- Report: [`docs/DRILL_2026-12-17.md`](docs/DRILL_2026-12-17.md).

### Evidence Files

- [`results/README.md`](results/README.md) - file index and metric derivation.
- [`results/drills/20261225/drill-summary.json`](results/drills/20261225/drill-summary.json) - machine-readable summary.
- [`results/drills/20261225/continuous-writes.jsonl`](results/drills/20261225/continuous-writes.jsonl) - all 567 requests.
- [`results/drills/20261225/activate-dr.log`](results/drills/20261225/activate-dr.log) - successful activation and canary.
- [`results/drills/20261225/drill-final-status.txt`](results/drills/20261225/drill-final-status.txt) - final AWS state.
- [`docs/DRILL_2026-12-25.md`](docs/DRILL_2026-12-25.md) - full drill report.

### Screenshots

Screenshots contain no passwords, keys, or tokens.

![Terraform apply complete](docs/images/01-terraform-validate-plan-apply.png)
*Terraform apply: 75 added, 0 changed, 0 destroyed.*

![Mumbai UI](docs/images/03a-primary-ui.png)
*Mumbai primary: database connected, read-only off.*

![Singapore DR UI](docs/images/03b-dr-ui.png)
*Singapore replica: read-only on with banner.*

![Singapore read](docs/images/05-dr-read-primary-db.png)
*A Mumbai note visible through read-only Singapore.*

![DR blocked before activation](docs/images/06-read-and-dr-locked.png)
*Singapore rejects writes with `403` before activation.*

![Promotion and activation](docs/images/07-promote-dr.png)
*Promotion, `/dr-ready`, replica status, and canary write.*

![Evidence summary](docs/images/08-drill-evidence.png)
*47 accepted, 520 `503`, 47/47 replicated, and final state.*

## Troubleshooting

- **`503` right after deploy:** instances are still booting or failing health checks. Wait and check target health and `/health`. During failover, Mumbai `503` is expected while its ASG is `0`.
- **`ValidationException: Parameter name must be a fully qualified name`:** on Git Bash, run `export MSYS_NO_PATHCONV=1` and retry `activate_dr.sh`.
- **`terraform destroy` fails on RDS:** set `db_deletion_protection = false`, apply, then destroy.
- **`terraform init` cannot find the backend bucket:** check the AWS account and `terraform/backend.tf`, or run `bootstrap/` for a fresh account.
- **Singapore returns `403` on `POST /api/notes`:** intended locked state. After promotion, run `activate_dr.sh` with `MSYS_NO_PATHCONV=1`.
- **Singapore returns `503` with `Database is still a read replica`:** activation is on but promotion is incomplete. Wait and check `/dr-ready`.
- **`fence_primary.sh` cannot stop primary RDS:** expected while the replica link exists. The ASG is already at `0`; promote, then rerun.
- **`verify_replication.py` lists missing notes:** replication is catching up. Wait and rerun; do not promote until it succeeds.
- **Continuous log has no `end` event:** create the stop file during failover. If missing, use the last request timestamp and record the caveat.
- **Tests fail with `ModuleNotFoundError`:** activate `.venv` and install `application/requirements.txt`.

## Challenges and Learnings

- **Manual failover prevents split brain.** Automatic Route 53 failback could send traffic to stale Mumbai after Singapore was promoted. Manual DNS and two DR write locks are safer for this lab.
- **Fencing order matters.** AWS refused to stop the primary while the replica was attached. Scaling the ASG to `0` stopped writes. After promotion broke the link, the second fence stopped the database.
- **Operator time affects RTO.** The Git Bash path error delayed activation. The 40.67-minute result includes it; promotion itself took 5.2 minutes.
- **RTO and RPO need test conditions.** Zero loss for a planned fence does not prove zero loss in an abrupt failure. Missing evidence was recorded, not hidden.
- **Secrets do not belong on instances or in Git.** Reading the password from SSM with a narrow IAM role kept credentials out of templates, logs, and user data.
- **CI helps without cloud access.** Formatting, validation, mocked tests, compile checks, and shell syntax checks catch mistakes without storing AWS keys in GitHub.

## Limitations

- No authentication, HTTPS/TLS, custom domain, WAF, rate limiting, or secret rotation.
- No automatic failover or failback.
- Route 53 switching and failback are untested against live Route 53.
- A real AWS regional outage is untested; only a controlled application-path failure simulation was run.
- CloudWatch alarms and SNS delivery were not live-tested.
- DR database is single-AZ and DR app runs one instance by default.
- Not production-ready. There is no availability or recovery guarantee.

## Future Improvements

- Test Route 53 failover and failback end to end.
- Extend the abrupt-failure simulation to real network isolation or database-failure modes.
- Test failback with row counts, checksums, and reconciliation.
- Live-test alarms.
- Add approval-gated CD with AWS OIDC if automated deployment is wanted.
- Add HTTPS, authentication, least-privilege rules, secret rotation, and security scanning.

## Cleanup and Resource Destruction

```bash
terraform -chdir=terraform destroy
```

- If `db_deletion_protection = true`, set it to `false`, apply, then destroy.
- If `db_skip_final_snapshot = false`, RDS creates final snapshots. Keep or delete them as needed.
- The bootstrap S3 state bucket is separate and intentionally retained for redeploy.
- KMS keys enter the normal AWS pending-deletion window before removal.
- Check that no RDS instances, ALBs, ASGs, NAT gateways, or SSM parameters remain.
- The 25 Dec 2026 stack was destroyed after evidence capture: `Destroy complete! Resources: 75 destroyed.`
- The 29 Dec 2026 stack was destroyed after the automated drill: `Destroy complete! Resources: 75 destroyed.`
- Post-destroy checks found no remaining `ha-*` RDS instances, ALBs, ASGs, or `/multi-region-ha` SSM parameters in either region.
