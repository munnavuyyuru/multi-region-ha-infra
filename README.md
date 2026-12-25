# Multi-Region HA Infrastructure Lab

[![CI](https://github.com/munnavuyyuru/multi-region-ha-infra/actions/workflows/ci.yml/badge.svg)](https://github.com/munnavuyyuru/multi-region-ha-infra/actions/workflows/ci.yml)

A hands-on AWS disaster recovery lab built with Terraform. A Flask notes API
runs behind an Application Load Balancer in Mumbai (`ap-south-1`), with a warm
standby in Singapore (`ap-southeast-1`) backed by an encrypted cross-region
PostgreSQL read replica. Failover and failback are manual, scripted around
safety checks, and documented with measured drill evidence and screenshots from
a live deployment.

> **Project status (25 Dec 2026):** The 2026-12-25 manual Path A failover drill
> completed against a live two-region deployment, and its screenshots are in
> [`docs/images/`](docs/images/). The application stack in `terraform/` is torn
> down after evidence capture; the bootstrap S3 state bucket is retained so the
> lab can be redeployed. Evidence from the 2026-12-17 and 2026-12-25 drills is in
> [`results/`](results/README.md).

## Contents

- [Project Overview](#project-overview)
- [Project Objectives](#project-objectives)
- [Technologies and Tools Used](#technologies-and-tools-used)
- [Architecture Diagram](#architecture-diagram)
- [Project Directory Structure](#project-directory-structure)
- [End-to-End Project Workflow](#end-to-end-project-workflow)
- [Prerequisites](#prerequisites)
- [Installation and Setup Instructions](#installation-and-setup-instructions)
- [Step-by-Step Implementation](#step-by-step-implementation)
- [CI/CD Pipeline Explanation](#cicd-pipeline-explanation)
- [Deployment Instructions](#deployment-instructions)
- [Configuration and Environment Variables](#configuration-and-environment-variables)
- [Screenshots](#screenshots)
- [Troubleshooting](#troubleshooting)
- [Challenges and Solutions](#challenges-and-solutions)
- [Key Learnings](#key-learnings)
- [Future Improvements](#future-improvements)

## Project Overview

This repository implements a small but realistic multi-region warm standby on
AWS. Mumbai is the primary region and receives writes. Singapore runs the same
Flask application against a cross-region RDS read replica, so it can already
serve reads while the primary is healthy. It cannot accept writes until an
operator promotes the replica and enables DR writes.

The project is designed around safe manual control, not automatic failover:

- **Two independent write locks in DR:** the Singapore app requires the SSM
  parameter `/multi-region-ha/dr/active` to be `true` **and** PostgreSQL to
  report `pg_is_in_recovery() = false`. A write to an activated but unpromoted
  replica returns `503`; a write to an inactive DR app returns `403`.
- **No split-brain DNS switching:** optional Route 53 health checks are
  monitoring-only and are not attached to the serving records. DNS changes only
  when an operator runs `scripts/dr/switch_traffic.sh` with an approval token.
- **Explicit failover order:** scale the Mumbai ASG to 0 and fence the primary
  database, promote the Singapore replica, stop the old Mumbai database after
  the replication link breaks, activate DR writes and prove a canary write, then
  switch DNS only if Route 53 was enabled. The full procedure is in
  [`docs/RUNBOOK.md`](docs/RUNBOOK.md) and the command flow below.
- **No automatic failback:** returning to Mumbai requires creating a new replica
  from the promoted Singapore database and reconciling data first.
- **Credentials are not baked into instances:** app instances use an IAM role
  to read the DB password from SSM Parameter Store (SecureString), enforce
  IMDSv2, and cache the password for 300 seconds by default.
- **Database-aware health checks:** `/health` runs `SELECT 1`, so an instance
  that loses its database connection becomes unhealthy in the target group.

### Current verified results

#### 2026-12-25 live drill

The 2026-12-25 drill redeployed the lab from empty remote state (75 resources
added), ran the manual Path A failover sequence, and captured nine screenshots.
The evidence is committed under [`results/`](results/README.md); the full report
with caveats is [`docs/DRILL_2026-12-25.md`](docs/DRILL_2026-12-25.md).

| Measurement | Result | Evidence |
|---|---|---|
| Seed baseline notes replicated | Not collected in this run (no seed manifest or replication verification saved) | [`drill-summary-20261225.json`](results/drill-summary-20261225.json) |
| Continuous writes acknowledged by Mumbai | 47 (note IDs 2–48) | [`continuous-writes-20261225.jsonl`](results/continuous-writes-20261225.jsonl), drill summary |
| Continuous requests rejected with `503` after fencing | 520 | same |
| Continuous workload window | `07:54:07.374Z` to `08:13:44.253Z` (last request; no end marker in log) | same |
| Acknowledged continuous writes visible on promoted DR | 47 / 47 | drill summary |
| Last acknowledged primary write | `07:55:43.619Z` | drill summary |
| First `503` after fencing | `07:55:45.697Z` | drill summary |
| Promotion start to ready | `08:04:56Z` to `08:10:08Z` (5.2 min) | drill summary, `T_PROMOTE_START_20261225.txt`, `T_PROMOTE_READY_20261225.txt` |
| First activation attempt | `08:21:49Z`; failed before SSM update due to Git Bash path conversion | [`activate-dr-20261225-attempt1-pathconv-error.log`](results/activate-dr-20261225-attempt1-pathconv-error.log) |
| First successful DR write (canary) | `08:36:24Z`, note ID 68, verified readable | [`activate-dr-20261225.log`](results/activate-dr-20261225.log), drill summary |
| Last accepted Mumbai write to first DR write | 40.67 min (includes operator retry delay) | drill summary |
| Acknowledged records lost in this drill | 0 (RPO 0 for this graceful planned fence only) | drill summary |
| DR notes after failover | 49 | drill summary |
| Final state | Primary ASG desired 0, primary DB stopped, DR DB available, DR read-only false, activation true, `/dr-ready` HTTP 200 | [`drill-final-status-20261225.txt`](results/drill-final-status-20261225.txt) |
| Route 53 traffic switch exercised | No | drill summary (`route53_exercised: false`) |

The zero-loss result applies only to a **graceful, planned fence**: Mumbai was
stopped after acknowledged writes had replicated. It does not measure an abrupt
regional failure. The 40.67-minute outage-to-write time includes the operator
retry delay caused by Windows Git Bash path conversion, and the drill did not
save a 25-record seed baseline. The continuous-write log has no stop/end event;
the summary uses the last request timestamp and records that caveat.

#### Earlier 2026-12-17 drill

The previous Path A drill used the same SSM activation-gate design and exercised
the seed baseline: 25/25 seed records replicated to Singapore, 12 continuous
writes acknowledged and 12/12 replicated, 372 requests rejected with `503`
after fencing, promotion took about 4.7 minutes, and last accepted Mumbai write
to first DR write was about 6.4 minutes. It also recorded 0 acknowledged records
lost for its graceful planned fence. See
[`docs/DRILL_2026-12-17.md`](docs/DRILL_2026-12-17.md) and the 2026-12-17 rows
in [`results/README.md`](results/README.md).

### Scope and known limitations

This is a lab and portfolio project, not production infrastructure. It has no
API authentication, runs over plain HTTP, and has no TLS, custom domain, rate
limiting, or secret rotation. The following have **not** been tested or are not
provided:

- Route 53 traffic switching and failback against a live hosted zone
- Abrupt primary failure and its RPO
- Automatic failover or automatic failback
- Live CloudWatch alarm triggering or SNS notification delivery
- A seed baseline in the 2026-12-25 drill run
- Production-grade availability, security, or an SLA

CloudWatch alarms and SNS topics were deployed by Terraform in the 2026-12-25
stack but were not live-tested (no alarm trigger or email confirmation was
verified). The DR database is single-AZ and the DR app runs one instance by
default. Both drills used the regional ALB DNS names directly.

## Project Objectives

- Build a two-region AWS warm standby entirely with reusable Terraform modules.
- Keep application instances in private subnets with no stored AWS credentials.
- Protect the standby database from accidental writes until an operator
  promotes it.
- Avoid automated failback to a stale, diverged Mumbai database.
- Create a repeatable, auditable manual failover procedure with preflight and
  rollback checks.
- Measure RTO and RPO with timestamped evidence instead of estimates.
- Add automated checks that catch Terraform, Python, and shell errors without
  needing AWS credentials in CI.
- Document architecture, operations, evidence, screenshots, limitations, and
  teardown clearly enough for another engineer to reproduce the lab.

## Technologies and Tools Used

| Layer | Technology | Used for |
|---|---|---|
| Cloud provider | AWS | VPCs, subnets, NAT/Internet gateways, security groups, EC2, ALB, Auto Scaling, RDS, KMS, SSM, S3, CloudWatch, SNS, optional Route 53 |
| Compute | EC2 Auto Scaling groups with launch templates | Run the Flask app on Amazon Linux 2023 (`t3.micro`) in private subnets |
| Application | Python, Flask, Flask-CORS | Notes API and JSON endpoints |
| Database driver / AWS SDK | `psycopg2-binary`, `boto3` | PostgreSQL connection and SSM parameter reads |
| Database | Amazon RDS for PostgreSQL 16 (`db.t3.micro`, gp3, KMS encrypted) | Multi-AZ primary in Mumbai and a cross-region asynchronous read replica in Singapore |
| Secrets and configuration | AWS Systems Manager Parameter Store | SecureString DB password in both regions and the Singapore DR activation flag |
| Identity | IAM role and instance profile, IMDSv2 | Read only the regional SSM parameter ARNs from EC2 instances |
| Networking | ALB (HTTP :80), VPC across 2 AZs, public/private subnets, IGW, NAT gateway | Public entry point and private application/database tiers |
| Monitoring | CloudWatch metric alarms and SNS topics | Primary RDS CPU, primary ALB 5xx, DR replica lag, DR ALB 5xx; optional email subscription |
| DNS / failover (optional) | Route 53 health checks and failover A records | Disabled by default; monitoring only, no automatic DNS switching |
| Infrastructure as Code | Terraform `>= 1.11.0`, AWS provider `~> 6.0` (locked at 6.74.0), Random provider `~> 3.0` | Provision and manage both regions; S3 backend with `use_lockfile = true` |
| Scripting | Python 3 standard library, Bash, AWS CLI, `curl`, Git Bash on Windows | Seed/verify tests, continuous write evidence, fencing, DR activation, and optional DNS switching |
| Frontend | Single-file HTML, CSS, vanilla JavaScript | Notes UI and region/replica status display |
| CI | GitHub Actions | Terraform format/validate, Python compile/tests, shell syntax checks |
| Version control | Git and GitHub | Source, evidence, screenshots, and CI workflow |

There are no Dockerfiles, Kubernetes manifests, Jenkinsfiles, or Ansible
playbooks in this repository. The Flask app runs directly on EC2 under a
systemd unit created by launch-template user data.

## Architecture Diagram

```mermaid
flowchart TB
    Client["Browser or API client"]

    subgraph DNS["Optional DNS layer (disabled by default)"]
        R53["Route 53<br/>failover A records and health checks<br/>manual switch only"]
    end

    Client -->|"HTTP :80"| R53
    R53 -->|"Mumbai primary record by default"| PrimaryALB
    R53 -.->|"manual switch target"| DRALB
    Client -.->|"direct ALB DNS during lab tests"| PrimaryALB
    Client -.->|"direct ALB DNS during lab tests"| DRALB

    subgraph Mumbai["Mumbai primary - ap-south-1"]
        PrimaryALB["Application Load Balancer<br/>public subnets, HTTP :80"]
        PrimaryASG["Auto Scaling Group<br/>Flask app :5000<br/>desired 2, private subnets"]
        PrimaryRDS[("RDS PostgreSQL 16 Multi-AZ<br/>private, KMS encrypted")]
        PrimarySSM["SSM Parameter Store<br/>database password SecureString"]
        PrimaryALB --> PrimaryASG
        PrimaryASG -->|"reads and writes"| PrimaryRDS
        PrimaryASG -.->|"IAM role GetParameter"| PrimarySSM
    end

    subgraph Singapore["Singapore DR - ap-southeast-1"]
        DRALB["Application Load Balancer<br/>public subnets, HTTP :80"]
        DRASG["Auto Scaling Group<br/>Flask app :5000<br/>desired 1, private subnets"]
        DRRDS[("RDS PostgreSQL 16 read replica<br/>single-AZ, private, KMS encrypted")]
        DRSSM["SSM Parameter Store<br/>DB password + DR activation flag"]
        DRALB --> DRASG
        DRASG -->|"reads; writes gated until activated"| DRRDS
        DRASG -.->|"IAM role GetParameter"| DRSSM
    end

    PrimaryRDS -->|"asynchronous cross-region replication"| DRRDS
```

This diagram shows the steady state before failover. During failover, Mumbai is
fenced, `ha-dr-postgres` is promoted to a standalone writable database, and the
activation parameter gates writes through the Singapore app.

Key infrastructure details from the Terraform code:

| Component | Configuration |
|---|---|
| Regions | Primary `ap-south-1`; DR `ap-southeast-1` via AWS provider alias `dr` |
| VPCs | Mumbai `10.0.0.0/16`; Singapore `10.1.0.0/16`, each with 2 AZs |
| Public subnets | Mumbai `10.0.1.0/24`, `10.0.2.0/24`; Singapore `10.1.1.0/24`, `10.1.2.0/24` |
| Private subnets | Mumbai `10.0.11.0/24`, `10.0.12.0/24`; Singapore `10.1.11.0/24`, `10.1.12.0/24` |
| App tier | EC2 Auto Scaling desired capacity 2 in Mumbai and 1 in Singapore, maximum 3 in each; app listens on port 5000 |
| ALB | Internet-facing HTTP listener on port 80, forwarding to app target group; target health check path `/health` |
| Database | PostgreSQL 16, `db.t3.micro`, 20 GB gp3 with max 30 GB, KMS-encrypted, `publicly_accessible = false` |
| Database availability | Mumbai primary `multi_az = true`; Singapore replica `multi_az = false`, async `replicate_source_db` from Mumbai |
| Database auth | DB name `haapp`, port `5432`, default username `haadmin`; password stored in SSM SecureString |
| State backend | Bootstrap stack creates an S3 bucket in `ap-south-1`; root stack uses S3 backend with encryption and `use_lockfile = true` |
| DR write gate | SSM parameter `/multi-region-ha/dr/active` defaults to `false` in Singapore and is ignored by Terraform after creation (`ignore_changes = [value]`) |
| Monitoring | Two SNS topics; four CloudWatch alarms for primary DB CPU, primary ALB 5xx, DR replica lag, and DR ALB 5xx |

The Route 53 records and health checks are created only when
`route53_failover.enabled = true`. The health checks monitor `/api/status` on
the Mumbai ALB and `/dr-ready` on the Singapore ALB, but are not attached to the
records. Both regions use the same `/multi-region-ha/database/password`
parameter name, with one independent SSM SecureString parameter in each region.

## Project Directory Structure

```text
.
├── .github/
│   └── workflows/
│       └── ci.yml
├── .gitignore
├── README.md
├── application/
│   ├── app.py
│   ├── requirements.txt
│   └── static/
│       └── index.html
├── bootstrap/
│   ├── .terraform.lock.hcl
│   ├── main.tf
│   ├── provider.tf
│   └── versions.tf
├── docs/
│   ├── DRILL_2026-12-17.md
│   ├── DRILL_2026-12-25.md
│   ├── RUNBOOK.md
│   ├── archive/
│   │   ├── README.md
│   │   ├── 2026-12-03-drill.md
│   │   └── 2026-12-05-drill/
│   │       ├── DR_DRILL_RUNBOOK.md
│   │       ├── EVIDENCE_SUMMARY.md
│   │       ├── drill_write_log_20261205-062845.csv
│   │       └── seed_primary.sh
│   └── images/
│       ├── 01-terraform-validate-plan-apply.png
│       ├── 02-terraform-outputs.png
│       ├── 03a-primary-ui.png
│       ├── 03b-dr-ui.png
│       ├── 04-primary-write.png
│       ├── 05-dr-read-primary-db.png
│       ├── 06-read-and-dr-locked.png
│       ├── 07-promote-dr.png
│       └── 08-drill-evidence.png
├── modules/
│   ├── application/
│   │   ├── main.tf
│   │   ├── output.tf
│   │   ├── user_data.sh.tftpl
│   │   ├── variables.tf
│   │   └── versions.tf
│   └── networking/
│       ├── main.tf
│       ├── output.tf
│       ├── variables.tf
│       └── versions.tf
├── results/
│   ├── README.md
│   ├── activate-dr-20261225-attempt1-pathconv-error.log
│   ├── activate-dr-20261225.log
│   ├── continuous-writes-20261217.jsonl
│   ├── continuous-writes-20261225.jsonl
│   ├── drill-final-status-20261217.txt
│   ├── drill-final-status-20261225.txt
│   ├── drill-summary-20261217.json
│   ├── drill-summary-20261225.json
│   ├── replication-verification.json
│   ├── seed-manifest-20261217.csv
│   ├── T_FENCE_20261225.txt
│   ├── T_PROMOTE_READY.txt
│   ├── T_PROMOTE_READY_20261225.txt
│   ├── T_PROMOTE_START.txt
│   ├── T_PROMOTE_START_20261225.txt
│   ├── T_WRITE_OK.txt
│   └── T_WRITE_OK_20261225.txt
├── scripts/
│   ├── README.md
│   ├── continuous_writes.py
│   ├── seed_primary.py
│   ├── verify_replication.py
│   └── dr/
│       ├── README.md
│       ├── activate_dr.sh
│       ├── fence_primary.sh
│       └── switch_traffic.sh
├── terraform/
│   ├── .terraform.lock.hcl
│   ├── backend.tf
│   ├── database.tf
│   ├── database_secret.tf
│   ├── database_variables.tf
│   ├── main.tf
│   ├── monitoring.tf
│   ├── monitoring_variables.tf
│   ├── outputs.tf
│   ├── provider.tf
│   ├── route53.tf
│   ├── route53_variables.tf
│   └── versions.tf
└── tests/
    ├── __init__.py
    └── test_app.py
```

### Important files and folders

| Path | Purpose |
|---|---|
| `bootstrap/main.tf` | Creates the encrypted, versioned, public-blocked S3 bucket used for Terraform remote state, plus a lifecycle rule for non-current versions and incomplete multipart uploads. Also creates a random bucket-name suffix and outputs the bucket name. |
| `bootstrap/provider.tf`, `versions.tf` | AWS provider for `ap-south-1` with default tags, and Terraform/provider version constraints. |
| `terraform/main.tf` | Wires the networking and application modules for both regions, sets desired capacities (2 primary, 1 DR), and creates the DR activation SSM parameter. |
| `terraform/database.tf` | Creates DB subnet groups, database security groups, KMS keys/aliases, the Mumbai Multi-AZ PostgreSQL primary, and the Singapore cross-region read replica. |
| `terraform/database_secret.tf` | Writes the DB password to SSM Parameter Store as a `SecureString` in both regions. |
| `terraform/database_variables.tf` | Database username, password validation (minimum 12 characters), backup retention, deletion protection, and snapshot variables. |
| `terraform/monitoring.tf` | Creates regional SNS topics/policies, optional email subscriptions, and four CloudWatch alarms; outputs the SNS topic ARNs. |
| `terraform/monitoring_variables.tf` | Defines the optional `alarm_email` variable and validation. |
| `terraform/route53.tf` | Optional health checks and PRIMARY/SECONDARY failover A records; records ignore alias changes so manual switches are not overwritten by `terraform apply`. |
| `terraform/route53_variables.tf` | Defines the `route53_failover` object (`enabled`, `zone_id`, `record_name`) and validates that zone ID and record name are present when enabled. |
| `terraform/provider.tf`, `versions.tf`, `backend.tf` | AWS providers for Mumbai (default) and Singapore (`dr` alias), Terraform/provider constraints, and the S3 remote backend. |
| `terraform/outputs.tf` | Outputs VPC/subnet IDs, ALB DNS names and zone IDs, target group ARNs, ASG names, database endpoints/identifiers/ports, and SNS topic ARNs. |
| `modules/networking/` | Reusable two-AZ VPC module: VPC, public/private subnets, Internet gateway, NAT gateway/EIP, route tables, and associations. |
| `modules/application/` | Reusable ALB, target group, listener, security groups, IAM role/profile, launch template, Auto Scaling group, and user-data template. Embeds app code and static UI from `application/` into gzipped/base64 user data so instances boot with the committed code. |
| `application/app.py` | Flask app and REST API: notes CRUD, `/health`, `/api/status`, `/api/replica-check`, and `/dr-ready`. Handles SSM password lookup/cache, DR activation checks, and PostgreSQL recovery checks. |
| `application/static/index.html` | Single-file notes UI with region badge, health/replica status cards, read-only banner, note form, and notes table. |
| `application/requirements.txt` | Python dependency constraints for Flask, Flask-CORS, boto3, and psycopg2-binary. |
| `scripts/seed_primary.py` | Inserts uniquely tagged baseline notes through the Mumbai API and writes a CSV manifest with client/server timestamps and server note metadata. |
| `scripts/verify_replication.py` | Checks the Singapore read replica API for every manifest record and writes a JSON verification report. |
| `scripts/continuous_writes.py` | Sends timestamped writes until a duration expires or an optional stop file appears, logging each request as JSON Lines for RPO evidence. |
| `scripts/dr/fence_primary.sh` | Scales the Mumbai ASG to 0 and attempts to stop the Mumbai RDS instance. If AWS refuses the stop while the read replica is attached, it prints alternatives; rerun it after promotion breaks the link. |
| `scripts/dr/activate_dr.sh` | Sets `/multi-region-ha/dr/active` to `true`, waits for `/dr-ready` 200, performs and verifies a canary write, and rolls the flag back to `false` on failure. Does not change DNS. On Windows Git Bash, run with `MSYS_NO_PATHCONV=1` so the leading-slash SSM parameter name is not converted to a Windows path. |
| `scripts/dr/switch_traffic.sh` | The only script that edits Route 53 records. Requires an explicit approval token; supports `--dry-run`; validates target readiness before submitting a change batch. |
| `docs/RUNBOOK.md` | Operator procedure for controlled Path A failover, evidence recording, failback outline, and teardown. |
| `docs/DRILL_2026-12-17.md` | Report for the 2026-12-17 drill with measured results, command context, and caveats. |
| `docs/DRILL_2026-12-25.md` | Report for the live 2026-12-25 drill, including the missing seed baseline, activation retry, and evidence caveats. |
| `docs/images/` | Screenshots captured during the 2026-12-25 deployment and drill. |
| `docs/archive/` | Historical 3 Dec and 5 Dec 2026 drill material from earlier designs; kept for history only and not current instructions. |
| `results/` | Evidence from the 2026-12-17 and 2026-12-25 drills: seed manifest, replication check, continuous-writes JSONL, timestamp markers, activation logs, summaries, and final status. |
| `tests/test_app.py` | Mocked `unittest` suite for health checks, JSON errors, DR write gating, replica recovery handling, canary write behavior, and password caching. |
| `.github/workflows/ci.yml` | CI workflow for Terraform formatting/validation, Python compilation/unit tests, and Bash syntax checks. |

`terraform/terraform.tfvars` and `bootstrap/terraform.tfstate` are intentionally
gitignored and not in the repository. Do not commit them.

## End-to-End Project Workflow

At a high level, the normal request path and the drill flow look like this:

1. **Create the state backend.** Run `bootstrap/` once in an AWS account. It
   creates the S3 bucket that stores the root stack's Terraform state.
2. **Deploy the root stack.** Terraform creates two isolated VPCs, two ALBs and
   Auto Scaling groups, the RDS primary and read replica, KMS keys, SSM
   parameters, and optional monitoring and Route 53 resources. The 2026-12-25
   deployment from empty state created 75 resources.
3. **Boot the app.** Each EC2 instance is launched from an Auto Scaling group
   and runs the Flask app on port 5000. The app calls SSM with its IAM role to
   get the DB password, connects to PostgreSQL over TLS (`sslmode=require`),
   and waits for `/health` to pass the ALB target check (`SELECT 1`).
4. **Serve reads and writes.** A browser hits the Mumbai ALB. The app writes
   notes to the Multi-AZ primary database. PostgreSQL streams those changes
   asynchronously to the Singapore read replica.
5. **Keep the standby locked.** The Singapore app can read notes before a
   failover, but writes return `403` because `/multi-region-ha/dr/active` is
   `false`. Even if that flag is set to `true`, a write returns `503` until
   PostgreSQL reports it is no longer in recovery.
6. **Prepare a drill.** Seed 25 uniquely tagged notes through Mumbai, verify
   they are visible through Singapore, and start the continuous writer with UTC
   timestamps so replication and RPO can be calculated from evidence. (The
   2026-12-25 run skipped the seed manifest step and is documented that way.)
7. **Fence Mumbai.** Run `scripts/dr/fence_primary.sh` to scale the primary ASG
   to 0 and attempt to stop the primary database. RDS may refuse to stop the
   primary while the read replica is still attached; the ASG being at 0 already
   stops the application from writing. The workload should switch from `201` to
   `503`.
8. **Promote Singapore.** Run `aws rds promote-read-replica` on
   `ha-dr-postgres` and wait for the instance to become available. Promotion is
   one-way in this lab and breaks the replication link.
9. **Stop the old primary database.** Rerun `fence_primary.sh`; with the replica
   link broken, the primary database can now be stopped.
10. **Activate DR writes and prove them.** Run `scripts/dr/activate_dr.sh`
    (with `MSYS_NO_PATHCONV=1` on Windows Git Bash). It sets the SSM flag, polls
    `/dr-ready`, posts a canary note, verifies the note can be read back, and
    restores the flag to `false` if any check fails.
11. **Switch DNS only if configured.** If Route 53 was enabled, run
    `scripts/dr/switch_traffic.sh --to dr --approve SWITCH-TO-SINGAPORE
    --dry-run` first, then without `--dry-run`. The script checks DR activation
    and readiness before submitting the Route 53 change batch. Route 53 was not
    enabled or exercised in either recorded drill.
12. **Record evidence and tear down.** Save timestamp markers, counts, statuses,
    summary JSON, and logs under `results/`; capture screenshots under
    `docs/images/`; then destroy the root stack. Keep the state bucket.
13. **Failback, if ever needed, is manual.** Create a new Mumbai database as a
    cross-region replica of promoted Singapore, wait for replication to catch
    up, reconcile writes made during the outage, promote it, set the DR flag
    back to `false`, and only then move traffic back. There is no automatic
    failback.

For the complete operator commands and safety notes, use
[`docs/RUNBOOK.md`](docs/RUNBOOK.md). The next sections follow the same numbered
flow with exact commands.

## Prerequisites

- An AWS account and credentials available through the AWS CLI credential chain
  or a named profile. The lab creates billable resources including NAT gateways,
  ALBs, EC2 instances, RDS instances, and KMS keys.
- IAM permissions to manage EC2, Auto Scaling, ELB/ALB, RDS, KMS, SSM, IAM, S3,
  CloudWatch, SNS, and (if enabled) Route 53 resources.
- Terraform `>= 1.11.0`. The repository's Terraform files use AWS provider
  `~> 6.0` (lock file currently pins `6.74.0`) and Random provider `~> 3.0` for
  the bootstrap stack.
- AWS CLI (v2 used in testing) for the failover and readiness commands.
- A Bash-compatible shell for the DR scripts and Bash examples. The project
  docs use Git Bash on Windows; Linux and macOS work as well.
- **Windows Git Bash note:** Git Bash converts arguments beginning with `/`
  before passing them to Windows executables such as `aws.exe`. Export
  `MSYS_NO_PATHCONV=1` before running SSM commands or `activate_dr.sh`, or AWS
  returns `ValidationException: Parameter name must be a fully qualified name`.
  PowerShell does not perform this conversion.
- Python 3 with `pip` for the Flask app tests and local dependency install. CI
  uses Python 3.11. The seed, verify, and continuous-write helper scripts use
  only the Python standard library; the app and unit tests need packages from
  `application/requirements.txt`.
- `curl` for the API/runbook checks.
- Optional, only for the Route 53 path: an existing public Route 53 hosted zone
  and a record name to use for failover. Leave Route 53 disabled for the normal
  lab flow.

No Docker, Kubernetes, Jenkins, or Ansible installation is required because
none of those tools are used in this repository.

## Installation and Setup Instructions

### 1. Clone the repository

```bash
git clone https://github.com/munnavuyyuru/multi-region-ha-infra.git
cd multi-region-ha-infra
```

### 2. Check tools and AWS credentials

```bash
terraform version
aws --version
python --version
aws sts get-caller-identity
```

Make sure the AWS identity is the account where you want to create the lab.
Configure credentials with your normal AWS CLI method (profile, SSO, or
environment variables). Do not put access keys in repository files.

### 3. Install local Python dependencies for tests

The helper scripts are standard-library only, but the app and unit tests need
the packages in `application/requirements.txt`.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r application/requirements.txt
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1` instead of
`source .venv/bin/activate`. The `.venv/` directory is gitignored.

### 4. Bootstrap the Terraform state bucket

Run this once per AWS account, or skip creation if a previous state bucket is
already managed by `bootstrap/` and you have its local state safely backed up.

```bash
cd bootstrap
terraform init
terraform plan
terraform apply
terraform output state_bucket_name
cd ..
```

Copy the output bucket name into `terraform/backend.tf` as the `bucket` value.
The backend is already configured for the `ap-south-1` region, key
`multi-region-ha/dev/terraform.tfstate`, encryption, and native S3 state locking
with `use_lockfile = true`. Keep `bootstrap/terraform.tfstate` safe; it is
gitignored and only exists on your machine.

### 5. Create the Terraform variable file

Create `terraform/terraform.tfvars` (gitignored; never commit it) using the
lab defaults as a starting point:

```hcl
db_username = "haadmin"
db_password = "<generate-a-random-password-at-least-12-characters>"

route53_failover = {
  enabled     = false
  zone_id     = ""
  record_name = ""
}

# Optional: subscribe alarm email addresses (AWS sends a confirmation email).
# alarm_email = "you@example.com"

# Optional: make backups/teardown more durable than lab defaults.
# db_backup_retention_period = 7
# db_deletion_protection     = true
# db_skip_final_snapshot     = false
```

Terraform creates the RDS database with this password and stores the same
password in an SSM `SecureString` parameter in each region. The Terraform state
also contains sensitive values, so protect the state bucket and never commit
`terraform.tfvars`, state files, or plan files.

### 6. Initialize, validate, and review

```bash
cd terraform
terraform init
terraform validate
terraform plan
```

Review the plan before applying. The plan should show resources in both Mumbai
and Singapore, including the ALB/ASG stacks, RDS primary and read replica, SSM
parameters, KMS keys, and optionally monitoring and Route 53 resources.

## Step-by-Step Implementation

The commands below follow the exact flow used for the live 2026-12-25 drill and
capture the same evidence files. Dated filenames use `20261225`; use the current
UTC date for a new drill so previous evidence is not overwritten. Run the
operator commands in one Git Bash session from the repository root, and the
continuous writer in a second Git Bash window.

On Windows Git Bash, start with:

```bash
cd "/c/Users/v venkata bhargav/Terraform-Scripts/multi-region-ha-infra"
export MSYS_NO_PATHCONV=1
export AWS_PAGER=""
```

`MSYS_NO_PATHCONV=1` is required before any AWS CLI call that passes an SSM
parameter name starting with `/` (including `activate_dr.sh`). If AWS
credentials are not picked up in Git Bash, set your profile first, for example:

```bash
export AWS_PROFILE=ha-project
aws sts get-caller-identity
```

### Step 1: Deploy the root infrastructure

From the repository root:

```bash
terraform -chdir=terraform init
terraform -chdir=terraform validate
terraform -chdir=terraform plan -out=lab.tfplan
terraform -chdir=terraform apply -input=false lab.tfplan
rm -f terraform/lab.tfplan
```

The saved plan lives at `terraform/lab.tfplan` and is gitignored as `*.tfplan`.
The 2026-12-25 deployment from empty remote state added 75 resources, 0 changed,
0 destroyed. After apply, export the ALB endpoints used by the scripts:

```bash
export PRIMARY_ALB="$(terraform -chdir=terraform output -raw primary_alb_dns_name)"
export DR_ALB="$(terraform -chdir=terraform output -raw dr_alb_dns_name)"
export PRIMARY_URL="http://${PRIMARY_ALB}"
export DR_URL="http://${DR_ALB}"
```

To view all outputs (including DB endpoints, subnet IDs, and SNS topic ARNs):

```bash
terraform -chdir=terraform output
```

### Step 2: Smoke-test both regional applications

Wait until both target groups show healthy instances. The instances run
`dnf install`, create a Python virtual environment, install requirements, write
the app and static UI, and start the systemd service, so first boot takes a few
minutes.

```bash
curl -fsS "http://${PRIMARY_ALB}/health"
curl -fsS "http://${PRIMARY_ALB}/api/status"
curl -fsS "http://${PRIMARY_ALB}/api/replica-check"

curl -fsS "http://${DR_ALB}/api/status"
curl -fsS "http://${DR_ALB}/api/replica-check"
```

Expected results:

- Mumbai `/api/status`: `database: connected`, region `ap-south-1`.
- Mumbai `/api/replica-check`: `is_read_replica: false`, `read_only_mode: false`.
- Singapore `/api/status`: `database: connected`, region `ap-southeast-1`.
- Singapore `/api/replica-check`: `is_read_replica: true`, `read_only_mode: true`.

Open `http://${PRIMARY_ALB}/` and `http://${DR_ALB}/` in a browser. The
interface shows the region badge, status cards, and a read-only banner on
Singapore. Confirm DR writes are locked by sending a direct `POST` to Singapore:

```bash
curl -i -X POST "http://${DR_ALB}/api/notes" \
  -H "Content-Type: application/json" \
  -d '{"content":"blocked DR write test"}'
```

Expected: `HTTP/1.1 403 Forbidden` and
`{"error":"DR application is not activated for writes"}`. A note created in the
Mumbai UI appears in the Singapore read-only UI through replication.

### Step 3: Seed baseline notes through Mumbai

These scripts talk to the public ALB API; they never connect directly to the
private RDS endpoint.

```bash
python scripts/seed_primary.py \
  --url "$PRIMARY_URL" \
  --count 25 \
  --out results/seed-manifest-20261225.csv
```

`seed_primary.py` first checks `/api/status` and `/api/replica-check` to make
sure it is talking to the Mumbai primary (`ap-south-1`, database connected, not
a read replica, not read-only). It inserts uniquely tagged notes with a run ID
and records client and server timestamps in the manifest CSV. `--count` accepts
20 to 30; the default is 25. Do not blindly rerun after a partial run because it
appends a new batch.

> **Evidence note:** the 2026-12-25 drill did not save a seed manifest or
> replication verification file, so its summary records
> `seed_baseline_collected: false`. The 2026-12-17 drill did run this step
> (25/25 replicated). Use dated filenames on every new drill.

### Step 4: Verify replication in Singapore

```bash
python scripts/verify_replication.py \
  --url "$DR_URL" \
  --manifest results/seed-manifest-20261225.csv \
  --out results/replication-verification-20261225.json
```

`verify_replication.py` requires the Singapore endpoint to report
`is_read_replica: true` and `read_only_mode: true`, then checks that every note
content from the manifest is visible through `/api/notes`. It writes a JSON
report and exits with status 2 if records are missing. If replication is still
catching up, wait briefly and run it again. Do not promote the replica until it
reports:

```text
SUCCESS: all seed records are visible in Singapore.
```

### Step 5: Start the continuous write workload

Open a second Git Bash window and leave the writer running while the failover
steps execute in the first window.

```bash
cd "/c/Users/v venkata bhargav/Terraform-Scripts/multi-region-ha-infra"
export PRIMARY_URL="http://$(terraform -chdir=terraform output -raw primary_alb_dns_name)"
rm -f results/continuous-writes-20261225.jsonl results/stop-continuous-20261225
python scripts/continuous_writes.py \
  "$PRIMARY_URL" \
  results/continuous-writes-20261225.jsonl \
  1800 \
  results/stop-continuous-20261225
```

The arguments are the Mumbai base URL, log path, duration in seconds (default
1800), and the optional stop-file path. The script writes a `start` event, one
JSON object per request (including `503` and `URLError` results), and an `end`
event when the duration expires or the stop file appears. Failed ALB HTML
responses are normalized so the log remains valid JSON Lines.

In the 2026-12-25 run the log recorded 567 requests between `07:54:07.374Z` and
`08:13:44.253Z`: 47 accepted (`201`, note IDs 2–48) and 520 rejected (`503`).
No stop marker/end event was written for that run, so the summary uses the last
request timestamp as the workload end. For a future run, always create the stop
file at Step 10 so the `end` event is recorded.

### Step 6: Fence Mumbai

In the first Git Bash window:

```bash
date -u +%Y-%m-%dT%H:%M:%SZ | tee results/T_FENCE_20261225.txt
PRIMARY_ALB="$PRIMARY_ALB" ./scripts/dr/fence_primary.sh
```

The script:

1. Scales `ha-primary-asg` to 0 (minimum and desired capacity).
2. Attempts to stop `ha-primary-postgres`.

If AWS refuses to stop the RDS instance because the cross-region read replica is
still attached, the script exits non-zero and prints alternatives. This is
expected before promotion: the ASG at 0 already takes the Mumbai application out
of service. Record the output and wait for the second window to log `503`
responses before promoting. Optionally confirm the ASG has no instances:

```bash
aws autoscaling describe-auto-scaling-groups \
  --region ap-south-1 \
  --auto-scaling-group-names ha-primary-asg \
  --query 'AutoScalingGroups[0].{Desired:DesiredCapacity,Instances:Instances[].InstanceId}' \
  --output json
```

In the 2026-12-25 drill, the fence marker was `07:55:35Z`, the last accepted
write was `07:55:43.619Z`, and the first `503` was `07:55:45.697Z`.

### Step 7: Promote the Singapore replica

Still in the first window:

```bash
date -u +%Y-%m-%dT%H:%M:%SZ | tee results/T_PROMOTE_START_20261225.txt

aws rds promote-read-replica \
  --region ap-southeast-1 \
  --db-instance-identifier ha-dr-postgres

aws rds wait db-instance-available \
  --region ap-southeast-1 \
  --db-instance-identifier ha-dr-postgres

date -u +%Y-%m-%dT%H:%M:%SZ | tee results/T_PROMOTE_READY_20261225.txt
```

The wait command can stay quiet for about 5–15 minutes. In the 2026-12-25
drill, promotion started at `08:04:56Z` and was ready at `08:10:08Z` (5.2
minutes). Confirm that the replica source is gone:

```bash
aws rds describe-db-instances \
  --region ap-southeast-1 \
  --db-instance-identifier ha-dr-postgres \
  --query 'DBInstances[0].{Status:DBInstanceStatus,ReplicaSource:ReadReplicaSourceDBInstanceIdentifier}' \
  --output json
```

Expected: `Status: available`, `ReplicaSource: null`. Promotion is one-way in
this lab; the old primary is not a valid failback target without reconciliation.

### Step 8: Stop the old Mumbai database

Now that promotion has broken the replication link, rerun the fence script:

```bash
PRIMARY_ALB="$PRIMARY_ALB" ./scripts/dr/fence_primary.sh
```

Check the primary database status and wait for `stopped` if it is still
stopping:

```bash
aws rds describe-db-instances \
  --region ap-south-1 \
  --db-instance-identifier ha-primary-postgres \
  --query 'DBInstances[0].DBInstanceStatus' \
  --output text
```

Do not restart Mumbai after promotion until the failback reconciliation
procedure has been completed.

### Step 9: Activate DR writes and prove a canary write

Run this only after promotion completes. Ensure `MSYS_NO_PATHCONV=1` is exported
if you are in Windows Git Bash.

```bash
export MSYS_NO_PATHCONV=1
set -o pipefail
DR_ALB="$DR_ALB" ./scripts/dr/activate_dr.sh 2>&1 | tee results/activate-dr-20261225.log
date -u +%Y-%m-%dT%H:%M:%SZ | tee results/T_WRITE_OK_20261225.txt
```

The script performs five checks:

1. Describes `ha-dr-postgres` and shows its status.
2. Sets `/multi-region-ha/dr/active` to `true` via SSM.
3. Polls `/dr-ready` until it returns HTTP 200.
4. Creates a `failover-canary-<UTC>` note through the DR API.
5. Reads `/api/notes` and verifies the canary is present. If any check fails,
   it rolls the activation parameter back to `false`.

Verify the promoted DR app:

```bash
curl -sS -w "\nHTTP %{http_code}\n" "http://${DR_ALB}/dr-ready"
curl -sS "http://${DR_ALB}/api/replica-check"; echo
aws ssm get-parameter \
  --region ap-southeast-1 \
  --name /multi-region-ha/dr/active \
  --query 'Parameter.Value' \
  --output text
```

Expected:

- `/dr-ready` → HTTP `200`, `{"status":"ready","region":"ap-southeast-1","database":"writable"}`
- `/api/replica-check` → `is_read_replica: false`, `read_only_mode: false`
- SSM parameter → `true`

In the 2026-12-25 run, the first activation attempt at `08:21:49Z` failed before
updating SSM with `ValidationException: Parameter name must be a fully qualified
name` because Git Bash converted the leading `/` in the parameter name. That
attempt is kept as
[`results/activate-dr-20261225-attempt1-pathconv-error.log`](results/activate-dr-20261225-attempt1-pathconv-error.log).
The retry with `MSYS_NO_PATHCONV=1` succeeded: canary
`failover-canary-20261225T083616Z` (note ID 68) was created at `08:36:24Z` and
verified readable. This retry delay is included in the recorded RTO.

**Screenshot:** capture the terminal showing promotion markers, DR database
status, `/dr-ready` HTTP 200, `/api/replica-check`, and the activation/canary
log as [`docs/images/07-promote-dr.png`](docs/images/07-promote-dr.png).

### Step 10: Stop the continuous writer and record final state

In the second Git Bash window, create the stop file and wait for the writer to
log `stop_file_seen` and `end` and exit:

```bash
touch results/stop-continuous-20261225
```

In the first window, record the final state:

```bash
{
  echo "Recorded: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "Primary ASG desired: $(aws autoscaling describe-auto-scaling-groups --region ap-south-1 --auto-scaling-group-names ha-primary-asg --query 'AutoScalingGroups[0].DesiredCapacity' --output text)"
  echo "Primary DB status: $(aws rds describe-db-instances --region ap-south-1 --db-instance-identifier ha-primary-postgres --query 'DBInstances[0].DBInstanceStatus' --output text)"
  echo "DR DB status: $(aws rds describe-db-instances --region ap-southeast-1 --db-instance-identifier ha-dr-postgres --query 'DBInstances[0].DBInstanceStatus' --output text)"
  echo "DR activation parameter: $(aws ssm get-parameter --region ap-southeast-1 --name /multi-region-ha/dr/active --query 'Parameter.Value' --output text)"
  echo "DR replica check: $(curl -fsS "http://${DR_ALB}/api/replica-check")"
  echo "DR /dr-ready: $(curl -fsS "http://${DR_ALB}/dr-ready")"
} | tee results/drill-final-status-20261225.txt
```

The 2026-12-25 final state recorded at `08:41:19Z` was:

```text
Primary ASG desired: 0
Primary DB status: stopped
DR DB status: available
DR activation parameter: true
DR replica check: is_read_replica=false, read_only_mode=false
DR /dr-ready: {"database":"writable","region":"ap-southeast-1","status":"ready"}
```

Build `results/drill-summary-20261225.json` from the timestamp markers, the
continuous-writes JSONL, the activation log, and a check of the acknowledged
write contents against the promoted DR `/api/notes` endpoint. In the 25 Dec
drill all 47 acknowledged continuous writes (contents derived as
`continuous-<sent_at_utc>-<seq:04d>`) were found on DR. The summary records:

- accepted/replicated/`503` counts and the lack of a continuous-writer end event;
- `seed_baseline_collected: false` and the missing seed baseline note;
- promotion duration, outage-to-write and promote-to-write timings;
- RPO 0 for this graceful planned fence only, plus the retry caveat;
- final ASG/DB/activation/readiness state and `route53_exercised: false`.

**Screenshot:** display the summary and final state snapshot and capture
[`docs/images/08-drill-evidence.png`](docs/images/08-drill-evidence.png).
The committed 2026-12-25 capture shows 47 accepted / 520 `503`, 47/47 replicated,
RPO 0 for the planned fence, the 40.67-minute outage-to-write including operator
retry, and the final state.

### Step 11: Optional Route 53 traffic switch

Only do this if the stack was deployed with `route53_failover.enabled = true`
and a real public hosted zone and record. Both recorded drills left Route 53
disabled and used the ALB DNS names directly. The Route 53 switching path has
**not** been exercised against live Route 53 in this project.

```bash
export PRIMARY_ALB_ZONE="$(terraform -chdir=terraform output -raw primary_alb_zone_id)"
export DR_ALB_ZONE="$(terraform -chdir=terraform output -raw dr_alb_zone_id)"
export ROUTE53_ZONE_ID="<public-hosted-zone-id>"
export ROUTE53_RECORD="app.example.com"

# Dry run first: validates readiness and prints the change batch.
./scripts/dr/switch_traffic.sh \
  --to dr --approve SWITCH-TO-SINGAPORE --dry-run

# Submit the change only after reviewing the dry run.
./scripts/dr/switch_traffic.sh \
  --to dr --approve SWITCH-TO-SINGAPORE
```

`switch_traffic.sh` requires the exact approval token, validates that the
target DR app is activated and ready, and never fails back automatically. The
reverse path (`--to mumbai --approve SWITCH-TO-MUMBAI`) refuses unless Mumbai
reports both `is_read_replica: false` and `read_only_mode: false`, which requires
the failback replication and reconciliation work described in
[`docs/RUNBOOK.md`](docs/RUNBOOK.md).

### Step 12: Tear down the lab

After screenshots and evidence are saved, destroy the root stack:

```bash
terraform -chdir=terraform destroy
```

If `db_deletion_protection = true` was set, change it to `false`, apply, and
then destroy. If `db_skip_final_snapshot = false`, RDS creates final snapshots
with the configured identifiers; handle those snapshots as data you may want to
keep or delete. The bootstrap S3 state bucket is separate and intentionally
retained so the lab can be redeployed. Check for leftover RDS instances, ALBs,
ASGs, NAT gateways, KMS keys (with their deletion window), and SSM parameters.
See [Destroy](#destroy) for the full teardown notes.

## CI/CD Pipeline Explanation

This repository currently has **CI only**, not CD. The workflow is defined in
[`.github/workflows/ci.yml`](.github/workflows/ci.yml) and runs on pushes to
`main` and on pull requests. It has read-only repository permissions and no AWS
credentials or repository secrets configured.

The workflow has two independent jobs that run on `ubuntu-latest`:

| Job | Steps | What it verifies |
|---|---|---|
| `terraform` | Checkout; install Terraform `1.15.8`; `terraform fmt -check -recursive`; in `bootstrap/`: `terraform init -backend=false -input=false` and `terraform validate`; in `terraform/`: the same init/validate steps | Terraform formatting and configuration validity in both stacks without touching the S3 backend |
| `python` | Checkout; install Python `3.11`; `python -m pip install -r application/requirements.txt`; `python -m compileall -q application scripts tests`; `python -m unittest discover -s tests -p "test_*.py" -v`; `bash -n scripts/dr/*.sh` | Python syntax, mocked application behavior, and Bash syntax for DR scripts |

What the pipeline does **not** do:

- It does not run `terraform plan` or `terraform apply`.
- It does not authenticate to AWS.
- It does not deploy the Flask app, databases, or DNS.
- It does not run `seed_primary.py`, `verify_replication.py`, or a DR drill.
- It does not publish a container image (there is no container build).

Deployment, failover, and teardown are intentionally manual from an operator
machine with AWS credentials. Adding an approval-gated deployment workflow would
require an AWS OIDC/IAM design and is listed under Future Improvements.

Local equivalents of the CI checks:

```bash
terraform fmt -check -recursive

cd bootstrap
terraform init -backend=false -input=false
terraform validate
cd ..

cd terraform
terraform init -backend=false -input=false
terraform validate
cd ..

python -m pip install -r application/requirements.txt
python -m compileall -q application scripts tests
python -m unittest discover -s tests -p "test_*.py" -v
bash -n scripts/dr/*.sh
```

The suite has 8 mocked tests covering health checks, database failure JSON
responses, read-replica write rejection, DR activation rejection, recovery-state
write rejection, successful note creation, note retrieval failure, and SSM
password caching. They do not need AWS credentials or a running database. The
Terraform format/validate checks, Python tests, and shell syntax check were
verified locally while preparing this README and during the live drill.

## Deployment Instructions

### Deploy or redeploy

1. Confirm you are in the target AWS account and have the required credentials:

   ```bash
   aws sts get-caller-identity
   ```

2. Confirm `terraform/terraform.tfvars` exists with a strong password and your
   desired options. For a fresh account, confirm `terraform/backend.tf` points
   at a bucket created by `bootstrap/` and that `bootstrap/terraform.tfstate` is
   backed up locally.

3. Initialize/validate and deploy the root stack from the repository root:

   ```bash
   terraform -chdir=terraform init
   terraform -chdir=terraform validate
   terraform -chdir=terraform plan -out=lab.tfplan
   terraform -chdir=terraform apply -input=false lab.tfplan
   rm -f terraform/lab.tfplan
   ```

   `terraform/lab.tfplan` is gitignored (`*.tfplan`). If you do not want a plan
   file, use `terraform -chdir=terraform apply` after reviewing the plan. The
   2026-12-25 deployment from empty remote state planned and applied 75
   resources in both regions.

4. Export the endpoints after deployment:

   ```bash
   export MSYS_NO_PATHCONV=1
   export PRIMARY_ALB="$(terraform -chdir=terraform output -raw primary_alb_dns_name)"
   export DR_ALB="$(terraform -chdir=terraform output -raw dr_alb_dns_name)"
   export PRIMARY_URL="http://${PRIMARY_ALB}"
   export DR_URL="http://${DR_ALB}"
   curl -fsS "http://${PRIMARY_ALB}/api/status"
   curl -fsS "http://${DR_ALB}/api/status"
   ```

5. Follow [Step-by-Step Implementation](#step-by-step-implementation) for the
   smoke test, seed/verify, continuous-write evidence, and failover drill. The
   script outputs and evidence files are not generated automatically by
   Terraform.

### Optional monitoring configuration

Set `alarm_email` in `terraform/terraform.tfvars` and apply to create regional
SNS email subscriptions for the four CloudWatch alarms. AWS sends a confirmation
email per subscription; confirm it to receive notifications. The alarms and SNS
topics were created by the 2026-12-25 stack, but live alarm triggering and email
delivery were not tested during the drill. The alarm topics are available as
outputs `primary_alert_topic_arn` and `dr_alert_topic_arn` from
`terraform/monitoring.tf`.

### Destroy

When finished, destroy the root stack to stop billable resources:

```bash
terraform -chdir=terraform destroy
```

If `db_deletion_protection = true` was set, change it to `false`, apply, and
then destroy. If `db_skip_final_snapshot = false`, RDS creates final snapshots
with the configured identifiers; handle those snapshots as data you may want
to keep or delete. The bootstrap S3 state bucket is separate and intentionally
retained; do not delete it while you still need remote state for redeploy.
Check for leftover RDS instances, ALBs, ASGs, NAT gateways, KMS keys (with
their deletion window), and SSM parameters. The 2026-12-25 root stack was torn
down after evidence capture; its evidence and screenshots remain in this
repository.

## Configuration and Environment Variables

### Terraform root variables

These variables are defined in `terraform/database_variables.tf`,
`terraform/route53_variables.tf`, and `terraform/monitoring_variables.tf` and
are set through `terraform/terraform.tfvars` or `-var` flags.

| Variable | Type / default | Purpose |
|---|---|---|
| `db_username` | string, default `haadmin` | PostgreSQL administrator username for the RDS instances and app |
| `db_password` | string, sensitive, no default; required; minimum 12 characters | PostgreSQL administrator password; written to RDS and SSM SecureString parameters in both regions |
| `db_backup_retention_period` | number, default `1`; valid 0-35 | Automated backup retention on the Mumbai primary RDS instance |
| `db_deletion_protection` | bool, default `false` | RDS deletion protection for primary and DR instances; set `true` for durable deployments |
| `db_skip_final_snapshot` | bool, default `true` | Skip final RDS snapshots on destroy; default is convenient for lab teardown |
| `db_final_snapshot_identifier` | string, default `ha-primary-postgres-final-snapshot` | Base final snapshot identifier when `db_skip_final_snapshot = false`; DR appends `-dr` |
| `route53_failover` | object, default `{ enabled = false, zone_id = "", record_name = "" }` | Enables optional Route 53 health checks and failover A records; requires both `zone_id` and `record_name` when enabled |
| `alarm_email` | string, default `""` | Optional email address subscribed to both regional SNS alarm topics; empty skips email subscriptions |

Important fixed values in the Terraform configuration:

- Primary region `ap-south-1` and DR region `ap-southeast-1`
- ASG desired capacity 2 in Mumbai and 1 in Singapore, maximum 3 in each
- PostgreSQL 16, `db.t3.micro`, 20 GB gp3 storage with max 30 GB
- Database name `haapp`, port `5432`, ALB HTTP port `80`, app port `5000`
- SSM password parameter `/multi-region-ha/database/password` in both regions
- DR activation parameter `/multi-region-ha/dr/active` in Singapore
- Terraform state key `multi-region-ha/dev/terraform.tfstate` in the configured
  S3 bucket, region `ap-south-1`, encrypted, with `use_lockfile = true`

### Application environment variables

The launch template writes these environment variables into the systemd unit
for `flaskapp.service` (`modules/application/user_data.sh.tftpl`):

| Variable | Value / source | Purpose |
|---|---|---|
| `APP_REGION` | `ap-south-1` in Mumbai; `ap-southeast-1` in Singapore | Region label returned by the app and shown in the UI |
| `DB_HOST` | Terraform RDS endpoint for the regional database | PostgreSQL host |
| `DB_NAME` | `haapp` | PostgreSQL database name |
| `DB_USER` | Terraform `db_username` (default `haadmin`) | PostgreSQL user |
| `DB_PORT` | `5432` | PostgreSQL port |
| `DB_PASSWORD_PARAMETER` | `/multi-region-ha/database/password` | SSM parameter read by the app with decryption |
| `SSM_REGION` | Same as the app region | Region for the SSM client |
| `DB_READ_ONLY` | `false` in Mumbai; `true` in Singapore | Initial application read-only setting when no DR activation parameter is configured |
| `DR_ACTIVATION_PARAMETER` | Empty in Mumbai; `/multi-region-ha/dr/active` in Singapore | When set, writes are allowed only when the parameter value is `true` |
| `PASSWORD_CACHE_SECONDS` | Optional; app default `300` if unset | Seconds to cache the DB password in memory |

The app's write gate works as follows: if `DR_ACTIVATION_PARAMETER` is empty,
writes are allowed when `DB_READ_ONLY` is not `true`; if it is set (Singapore),
writes are allowed only when the SSM parameter decrypted value is `true`, and
the database must also report `pg_is_in_recovery() = false`.

### Script environment variables

These are read by helper and DR scripts; none are secrets.

| Variable | Default / source | Used by |
|---|---|---|
| `PRIMARY_URL` | Must be set for seed script, or pass `--url` | `scripts/seed_primary.py` |
| `DR_URL` | Must be set for verify script, or pass `--url` | `scripts/verify_replication.py` |
| `PRIMARY_ALB` | `terraform output -raw primary_alb_dns_name` | `fence_primary.sh`, `switch_traffic.sh` |
| `PRIMARY_ALB_ZONE` | `terraform output -raw primary_alb_zone_id` | `switch_traffic.sh` |
| `DR_ALB` | `terraform output -raw dr_alb_dns_name` | `activate_dr.sh`, `switch_traffic.sh` |
| `DR_ALB_ZONE` | `terraform output -raw dr_alb_zone_id` | `switch_traffic.sh` |
| `ROUTE53_ZONE_ID` | Public hosted zone ID (required only for DNS switch) | `switch_traffic.sh` |
| `ROUTE53_RECORD` | Record name such as `app.example.com` (only for DNS switch) | `switch_traffic.sh` |
| `PRIMARY_REGION` | Default `ap-south-1` | `fence_primary.sh` |
| `PRIMARY_ASG` | Default `ha-primary-asg` | `fence_primary.sh` |
| `PRIMARY_DB` | Default `ha-primary-postgres` | `fence_primary.sh` |
| `DR_REGION` | Default `ap-southeast-1` | `activate_dr.sh`, `switch_traffic.sh` |
| `DR_DB_ID` | Default `ha-dr-postgres` | `activate_dr.sh` |
| `DR_ACTIVATION_PARAM` | Default `/multi-region-ha/dr/active` | `activate_dr.sh`, `switch_traffic.sh` |
| `MSYS_NO_PATHCONV` | Set to `1` on Windows Git Bash before AWS CLI calls with leading-slash SSM parameter names | `activate_dr.sh`, manual `aws ssm` commands |

The Terraform backend bucket name is configured in `terraform/backend.tf`.
For a new account, replace the `bucket` value with the output from your own
`bootstrap/` run before running `terraform init` in the root module.

## Screenshots

These screenshots were captured during the live 2026-12-25 deployment and
failover drill. The stack was torn down afterward, so the ALB DNS names shown
are no longer live. The images contain no database password, access key, token,
or personal email address. The Terraform outputs image includes the AWS account
ID inside ARN strings, as Terraform prints it.

### Terraform apply complete

![Terraform apply completed](docs/images/01-terraform-validate-plan-apply.png)

`Apply complete! Resources: 75 added, 0 changed, 0 destroyed.` This image is
cropped to the completion line; it does not show the earlier `validate`, `plan`,
or per-resource apply output.

### Terraform outputs

![Terraform outputs](docs/images/02-terraform-outputs.png)

Regional outputs including ALB DNS names and zone IDs, RDS endpoints, VPC and
subnet IDs, ASG names, and SNS topic ARNs.

### Mumbai primary web UI

![Mumbai primary web UI](docs/images/03a-primary-ui.png)

Mumbai shows region `ap-south-1`, health running, database connected, replica
check `Primary`, and read-only mode `No`.

### Singapore DR web UI

![Singapore DR web UI](docs/images/03b-dr-ui.png)

Singapore shows region `ap-southeast-1`, health running, database connected,
replica check `Read Replica`, read-only mode `Yes`, and the orange read-only
banner.

### Note created in Mumbai

![Note created in Mumbai](docs/images/04-primary-write.png)

The note “Multi-region test note from Mumbai” was created through the Mumbai UI
(note ID 1, 12:54:26 pm local time) and appears in the Mumbai notes table.

### Same note visible in read-only Singapore

![DR reads the Mumbai note](docs/images/05-dr-read-primary-db.png)

The Singapore UI, still a read-only replica, shows the same note ID 1 with the
read-only banner and disabled note form.

### DR write blocked before activation

![DR write blocked with 403](docs/images/06-read-and-dr-locked.png)

A direct `POST /api/notes` to the Singapore ALB returns `HTTP/1.1 403
Forbidden` with `{"error":"DR application is not activated for writes"}`.

### Promotion, `/dr-ready`, and canary activation

![DR promotion and activation](docs/images/07-promote-dr.png)

After promotion, `/dr-ready` returns HTTP 200, `/api/replica-check` reports
`is_read_replica: false` and `read_only_mode: false`, and `activate_dr.sh`
prints the canary response (note ID 68) plus `DR is activated and write-verified.`

### Drill evidence summary

![Drill evidence summary](docs/images/08-drill-evidence.png)

The 2026-12-25 evidence summary: 47 continuous writes accepted and 520 rejected
with `503`, 47/47 acknowledged writes found on DR, no seed baseline collected in
this run, promotion 5.2 min, outage-to-write 40.67 min including the activation
retry, RPO 0 for this graceful planned fence, and final primary/DR state.

No green-CI screenshot is committed; use the workflow badge at the top or the
GitHub Actions page for the latest checks.

## Troubleshooting

| Symptom | Likely cause | Resolution |
|---|---|---|
| `terraform init` says the S3 backend bucket does not exist or access is denied | Wrong AWS account/profile/region, bucket was removed, or `terraform/backend.tf` still points at another account's bucket | Use the account where `bootstrap/` was applied, confirm the bucket name in `backend.tf`, and run `bootstrap/` first for a fresh account. Do not delete or overwrite state to work around backend errors. |
| `terraform destroy` fails on an RDS instance | `db_deletion_protection = true` | Set it to `false` in `terraform/terraform.tfvars`, run `terraform apply`, then run `terraform destroy`. |
| ALB returns `503` immediately after deploy | Instances are still bootstrapping (user data installs packages and starts the app), target group health check is failing, or ASG is at 0 | Wait for instance initialization, check target group health in AWS, and inspect `/health`. During a drill, Mumbai ALB `503` after fencing is expected because the ASG is scaled to 0. |
| `activate_dr.sh` fails at `PutParameter` with `ValidationException: Parameter name must be a fully qualified name` | Running in Windows Git Bash, which converted `/multi-region-ha/dr/active` into a Windows path before calling `aws.exe` | Run `export MSYS_NO_PATHCONV=1` in the same shell, then rerun `activate_dr.sh`. This happened on the first 2026-12-25 activation attempt; the retry succeeded. |
| `POST /api/notes` to Singapore returns `403` with `DR application is not activated for writes` | `/multi-region-ha/dr/active` is `false` or could not be read | This is the intended locked state before failover. After promotion, run `export MSYS_NO_PATHCONV=1` and `DR_ALB="$DR_ALB" ./scripts/dr/activate_dr.sh`, then verify `/dr-ready`. |
| `POST /api/notes` to Singapore returns `503` with `Database is still a read replica` | The SSM activation flag is `true` but the RDS replica has not been promoted yet | Finish `aws rds promote-read-replica` and wait for the database to become available. `/dr-ready` also returns `503` with `Database is still a read replica`. |
| `/dr-ready` returns `503` with `status: not_ready` | Activation pending, replica still in recovery, or database verification failed | Check the `reason` field. Run activation only after promotion; if verification failed, inspect the app log and RDS connectivity. |
| `fence_primary.sh` cannot stop the primary database | AWS refuses to stop an RDS instance while the cross-region read replica is still attached | This is expected before promotion. The ASG has already been scaled to 0; promote the Singapore replica, then rerun `fence_primary.sh` to stop the old primary database. Do not restart Mumbai after promotion. |
| The continuous-write log has no `end` event | The stop file was not created before the writer window closed, or the writer was interrupted | Use the last request timestamp as the workload end and record that caveat in the drill summary. For future runs, create `results/stop-continuous-<date>` and wait for the `end` event. |
| `verify_replication.py` exits with status 2 and lists missing records | Asynchronous replication has not caught up yet | Wait briefly and rerun verification. Do not promote the Singapore replica until it reports all records found. |
| Seed or verify script rejects the endpoint | Script is pointed at the wrong ALB, or the database is already in the wrong role (for example, verifying after promotion) | `seed_primary.py` requires Mumbai `ap-south-1`, database connected, `is_read_replica: false`, `read_only_mode: false`. `verify_replication.py` requires Singapore `ap-southeast-1`, `is_read_replica: true`, `read_only_mode: true` before promotion. |
| `switch_traffic.sh` refuses to run | Required environment variables are missing, target readiness checks failed, or approval token is wrong | Provide `ROUTE53_ZONE_ID`, `ROUTE53_RECORD`, ALB DNS/zone variables, and the exact approval token (`SWITCH-TO-SINGAPORE` for `--to dr`). Run `--dry-run` first. Route 53 failover is disabled by default. |
| Unit tests fail with `ModuleNotFoundError` for `boto3`, `flask`, or `psycopg2` | Dependencies from `application/requirements.txt` are not installed in the active Python environment | Activate the virtual environment and run `python -m pip install -r application/requirements.txt`. |
| An archived drill report disagrees with its CSV counts or error text | Older Dec 3/5 drills used earlier designs and contain known inconsistencies documented in the archive | Use the current runbook and the 2026-12-17/2026-12-25 evidence for current behavior; see [`docs/archive/README.md`](docs/archive/README.md). |

## Challenges and Solutions

| Challenge | Solution implemented |
|---|---|
| Automatic Route 53 failback could point DNS back to a stale Mumbai database after Singapore was promoted, causing split brain | Route 53 health checks are monitored only and are not attached to serving records. Traffic moves only through `switch_traffic.sh`, which requires an approval token and checks the target. Failback requires explicit replication and reconciliation. Route 53 remains untested live. |
| Making DR writes safe to enable in an emergency | Two independent conditions are required: the SSM parameter must be `true` and PostgreSQL must report `pg_is_in_recovery() = false`. `activate_dr.sh` waits for `/dr-ready` 200, performs a canary write, verifies it can be read back, and rolls the flag back if anything fails. |
| Fencing the primary while it still has a cross-region read replica | AWS refused to stop the primary RDS instance while the replica was attached in the 2026-12-25 drill. Scaling the ASG to 0 immediately removed the write path; after promotion broke the replication link, rerunning `fence_primary.sh` stopped the primary database. |
| Windows Git Bash corrupting SSM parameter names | Git Bash converts leading-slash arguments to Windows paths before calling `aws.exe`. Exporting `MSYS_NO_PATHCONV=1` fixed activation; the failed first attempt is preserved in `results/` and the retry delay is included in the measured RTO. |
| Terraform replacing resources or undoing manual failover actions | `create_before_destroy` is not set on fixed-name resources where it would collide during replacement (ALBs, target groups, Auto Scaling groups, RDS instances). Lifecycle `ignore_changes` preserves manual changes to the DR activation parameter, Route 53 record aliases, and the DR replica's `replicate_source_db` after promotion. |
| Unclear database/application health behind the ALB | `/health` runs `SELECT 1` instead of only checking that the process is running. It returns JSON `503` when the database is unreachable, and API routes return JSON errors rather than exposing Flask HTML error pages or internal exception text. |
| Measuring RTO and RPO from real evidence | Seed notes are uniquely tagged and timestamped; continuous writes log every request in UTC as JSON Lines, including failed `503` responses. Drill summary JSON and timestamp marker files let timings and lost/acknowledged records be recalculated. The 2026-12-17 malformed CSV log was normalized with its raw SHA-256 recorded; the 2026-12-25 run's missing seed and missing writer end marker are recorded as caveats rather than hidden. |
| Keeping database credentials out of EC2 instances and logs | The password lives in SSM Parameter Store as a `SecureString`. Each instance's IAM role allows `ssm:GetParameter` only on its regional parameter ARNs, IMDSv2 is enforced, and the app caches the password briefly. `user_data.sh.tftpl` deliberately does not use `bash -x`, and app code is embedded as gzip/base64 to avoid exposing values in Terraform templates. |
| Reducing lab cost and avoiding leftover resources | Instances use small `t3.micro`/`db.t3.micro` classes, DR is a single-AZ warm standby, and lab defaults favor teardown (`skip_final_snapshot = true`, `deletion_protection = false`, 1-day backup retention). The stack was destroyed after evidence capture; the state bucket is retained for redeploy. |
| Catching configuration and code errors without cloud credentials | GitHub Actions runs Terraform formatting and validation for both stacks, Python compile checks and mocked Flask unit tests, and Bash syntax checks for DR scripts. |

## Key Learnings

- **Disaster recovery is an operating procedure, not just a replica.** Creating
  a read replica is only one step. Fencing the old primary, promoting in the
  right order, proving a write path, and recording evidence are what make the
  result measurable.
- **RTO and RPO claims need their test conditions attached.** The 2026-12-25
  drill lost 0 acknowledged continuous writes (47/47 replicated) for a graceful
  planned fence, but its 40.67-minute outage-to-write includes an operator retry
  delay and it did not collect a seed baseline; it also did not test an abrupt
  regional failure. The earlier 2026-12-17 drill had about 6.4 minutes under a
  different run. Comparisons need those conditions stated.
- **Operator friction counts in real RTO.** The Git Bash path-conversion error
  added a real delay between promotion and the first DR write. Automating the
  parameter write or documenting the Windows environment requirement reduces
  that risk.
- **Fencing order matters when RDS still has a replica attached.** Scaling the
  application to 0 works immediately, but stopping the database can require
  promotion first to break the replication link.
- **Automatic failover and automatic failback are different problems.** DNS
  health checks can move traffic in both directions; automated failback can
  create split brain while the former primary still has a stale database.
  Manual gates were a deliberate tradeoff for this lab.
- **Terraform needs care around mutable operational state.** Replacement
  lifecycles, `ignore_changes`, remote state security, and manual DR actions all
  interact. State files and old bucket versions can also retain sensitive data.
- **Health checks and error shapes matter.** A process-only health check hides
  database outages, and HTML `500` pages are harder to diagnose from a script
  or load balancer than structured JSON errors.
- **Evidence logs should be complete by construction.** Use one JSON object per
  line, timestamp every operation, and always write the stop/end event. The
  2026-12-25 log lacked an end marker and the seed baseline, which had to be
  documented as evidence gaps.
- **Windows path conversion is a real AWS CLI gotcha.** `MSYS_NO_PATHCONV=1`
  is required in Git Bash when passing leading-slash SSM parameter names.
- **Cheap CI still catches expensive mistakes.** Formatting, validation,
  compile checks, mocked tests, and shell syntax checks catch a lot without
  storing AWS credentials in CI.

## Future Improvements

- **Run the seed baseline on every drill** and save the dated manifest and
  replication verification so every drill has both static and continuous-write
  evidence. The 2026-12-25 run skipped this step.
- **Automate summary generation and the stop-file lifecycle.** A small script
  can compute the drill summary from timestamp markers, the continuous-writes
  JSONL, and the activation log, including checking every acknowledged content
  on DR; the 2026-12-25 summary was assembled manually.
- **Test Route 53 failover and failback end-to-end** in a dedicated lab account
  with a real public hosted zone, validating DNS propagation and the
  `switch_traffic.sh` preflight/change-batch path.
- **Exercise abrupt-failure scenarios** to measure unplanned RPO/RTO separately
  from the graceful planned-fence result.
- **Add a failback drill and reconciliation checks** (row counts, checksums,
  and application-level reconciliation) before considering any failback
  automation.
- **Test monitoring live:** trigger CloudWatch alarms and confirm SNS
  subscriptions, and add a CloudWatch dashboard, log aggregation, and a Route 53
  health-check alarm if desired.
- **Add a gated CD workflow** using AWS OIDC and an approval environment for
  `terraform plan`/`apply`; the current GitHub Actions workflow is CI only.
- **Harden toward production if the goal changes:** API authentication, HTTPS
  via ACM/custom domain, WAF or rate limiting, secret rotation, least-privilege
  egress rules, restrictive remote-state access, and a Multi-AZ DR database with
  capacity matching production expectations.
- **Expand automated testing** with integration tests against a disposable
  PostgreSQL/API environment and Terraform policy/security scanning in CI.
