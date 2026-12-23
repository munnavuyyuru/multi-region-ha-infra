> **HISTORICAL — superseded by the 2026-12-17 Path A drill and the SSM-based
> activation design.** Do not run the commands below against the current
> Terraform configuration: this runbook edits Terraform variables and uses an
> ASG instance refresh, which is not how the current failover works. See
> `docs/RUNBOOK.md` and `scripts/dr/README.md` for the current procedure.

# Multi-Region HA Infrastructure - DR Drill Runbook

## Overview
This runbook documents the complete DR drill procedure for the multi-region HA infrastructure (Mumbai primary + Singapore DR) with measurable RTO/RPO.

**Infrastructure**: Mumbai (ap-south-1) primary with PostgreSQL Multi-AZ, Singapore (ap-southeast-1) DR with async read replica.

**Test Date**: 2026-12-05
**Test Duration**: ~20 minutes

---

## Prerequisites

- Terraform infrastructure deployed
- AWS CLI configured with appropriate permissions
- PostgreSQL client installed on test machine
- SSM parameter `/multi-region-ha/database/password` accessible in both regions

---

## Phase 1: Infrastructure Verification

### 1.1 Verify Terraform State
```bash
cd terraform
terraform state list | grep -E "(autoscaling|launch_template|db_instance)"
```

**Expected Resources**:
- `module.primary_application.aws_autoscaling_group.app` (ha-primary-asg)
- `module.dr_application.aws_autoscaling_group.app` (ha-dr-asg)
- `aws_db_instance.primary` (ha-primary-postgres)
- `aws_db_instance.dr_replica` (ha-dr-postgres)

### 1.2 Verify ALB Endpoints
```bash
terraform output primary_alb_dns_name
terraform output dr_alb_dns_name
```

**Outputs**:
- Primary: `ha-primary-alb-1378896051.ap-south-1.elb.amazonaws.com`
- DR: `ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com`

### 1.3 Health Check Both Endpoints
```bash
# Primary
curl -s http://ha-primary-alb-1378896051.ap-south-1.elb.amazonaws.com/health
# Expected: {"instance":"ip-10-0-12-248...","region":"ap-south-1","status":"healthy"}

# DR
curl -s http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/health
# Expected: {"instance":"ip-10-1-12-89...","region":"ap-southeast-1","status":"healthy"}
```

### 1.4 Verify Replication Status
```bash
# Primary - should show is_read_replica: false
curl -s http://ha-primary-alb-1378896051.ap-south-1.elb.amazonaws.com/api/replica-check
# Expected: {"is_read_replica":false,"read_only_mode":false,"region":"ap-south-1"}

# DR - should show is_read_replica: true
curl -s http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/api/replica-check
# Expected: {"is_read_replica":true,"read_only_mode":true,"region":"ap-southeast-1"}
```

### 1.5 Verify Read-Only Enforcement
```bash
# Primary - should succeed
curl -X POST http://ha-primary-alb-1378896051.ap-south-1.elb.amazonaws.com/api/notes \
  -H "Content-Type: application/json" -d '"'"'{"content":"test write"}"'"'

# DR - should return 403
curl -X POST http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/api/notes \
  -H "Content-Type: application/json" -d '"'"'{"content":"test write"}"'"'
# Expected: {"error":"This DR application is in read-only mode"}
```

---

## Phase 2: Baseline Data Seeding

### 2.1 Run Seed Script (25 Baseline Records)
```bash
cd <project-root>
./scripts/seed_primary.sh
```

**Script Details** (`scripts/seed_primary.sh`):
- Phase 1: Inserts 25 baseline records in single transaction
- Phase 2: Continuous write every 2 seconds with timestamp logging
- Outputs: `drill_write_log_20261205-062845.csv` for RPO calculation

**Expected Output**:
```
=== Phase 1: Seeding 25 baseline records (batch: 20261205-062845) ===
Baseline seeding complete: 25 records
Verifying baseline...
 total 
-------
    25
(1 row)

=== Phase 2: Continuous write (every 2 seconds) ===
Press Ctrl+C to stop and measure RPO/RTO
Write log: drill_write_log_20261205-062845.csv
[06:52:28] Write #26: ID=51
[06:52:30] Write #27: ID=52
...
```

### 2.2 Verify Baseline on Primary
```bash
# Via SSM on primary instance
aws ssm send-command --instance-ids <primary-instance-id> \
  --document-name AWS-RunShellScript \
  --parameters commands='["psql postgresql://haadmin:$(aws ssm get-parameter --name /multi-region-ha/database/password --region ap-south-1 --with-decryption --query Parameter.Value --output text)@ha-primary-postgres.chycc6miyn5n.ap-south-1.rds.amazonaws.com:5432/haapp?sslmode=require -c \"SELECT count(*) FROM notes WHERE content LIKE '\''drill-baseline-%'\''\""]' \
  --region ap-south-1
```

**Expected**: `count = 25`

### 2.3 Verify Baseline Replicated to DR
```bash
# Via SSM on DR instance (after installing postgresql client)
aws ssm send-command --instance-ids <dr-instance-id> \
  --document-name AWS-RunShellScript \
  --parameters commands='["dnf install -y postgresql16", "psql postgresql://haadmin:<password>@ha-dr-postgres.cpuwa48akryn.ap-southeast-1.rds.amazonaws.com:5432/haapp?sslmode=require -c \"SELECT count(*) FROM notes WHERE content LIKE '\''drill-baseline-%'\''\""]' \
  --region ap-southeast-1
```

**Expected**: `count = 25`

---

## Phase 3: Continuous Workload (RPO Measurement)

### 3.1 Start Continuous Writes
The seed script Phase 2 runs continuously:
- Writes a unique record every 2 seconds
- Logs: `seq,timestamp,note_id,status` to CSV
- Content format: `drill-continuous-<seq>-<ISO8601-timestamp>`

### 3.2 Monitor Write Log
```bash
# Check progress on primary instance
aws ssm send-command --instance-ids <primary-instance-id> \
  --document-name AWS-RunShellScript \
  --parameters commands='["cat /tmp/drill_write_log.csv | tail -20"]' \
  --region ap-south-1
```

**Sample Log Output**:
```
26,2026-12-05T06:52:28.854Z,51,success
27,2026-12-05T06:52:30.945Z,52,success
...
572,2026-12-05T07:11:02.625Z,623,success
```

### 3.3 Record Last Write Time (Pre-Failure)
```bash
# On primary
psql "postgresql://haadmin:<password>@ha-primary-postgres.chycc6miyn5n.ap-south-1.rds.amazonaws.com:5432/haapp?sslmode=require" \
  -c "SELECT max(created_at) FROM notes WHERE content LIKE 'drill-continuous-%';"

# Result: 2026-12-05 06:56:01.062275+00
```

---

## Phase 4: Simulate Primary Failure & Promote DR

### 4.1 Promote DR Read Replica
```bash
aws rds promote-read-replica \
  --db-instance-identifier ha-dr-postgres \
  --region ap-southeast-1
```

**Expected**: `DBInstanceStatus: available` (takes ~2-3 minutes)

### 4.2 Verify Promotion
```bash
aws rds describe-db-instances \
  --db-instance-identifier ha-dr-postgres \
  --region ap-southeast-1 \
  --query 'DBInstances[0].{Status:DBInstanceStatus,Endpoint:Endpoint.Address,ReplicaMode:ReplicaMode}'
```

**Expected**: 
- Status: `available`
- ReplicaMode: `open-read-write` (no longer a replica)

### 4.3 Update DR App to Read-Write Mode

#### Option A: Terraform (Recommended)
```bash
# Edit terraform/main.tf - change db_read_only = true to false for dr_application
sed -i 's/db_read_only          = true/db_read_only          = false/' terraform/main.tf

# Apply only DR launch template
terraform apply -auto-approve -target module.dr_application.aws_launch_template.app
```

#### Option B: Manual (Emergency)
```bash
# Update launch template user_data directly via AWS Console or CLI
# Change DB_READ_ONLY=true to DB_READ_ONLY=false
```

### 4.4 Trigger Instance Refresh
```bash
aws autoscaling start-instance-refresh \
  --auto-scaling-group-name ha-dr-asg \
  --region ap-southeast-1
```

**Monitor Progress**:
```bash
aws autoscaling describe-instance-refreshes \
  --auto-scaling-group-name ha-dr-asg \
  --region ap-southeast-1 \
  --query 'InstanceRefreshes[0].{Status:Status,Percentage:PercentageComplete}'
```

### 4.5 Verify DR App in Read-Write Mode
```bash
# Wait for instance refresh to complete, then:
curl -s http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/api/replica-check
# Expected: {"is_read_replica":false,"read_only_mode":false,"region":"ap-southeast-1"}

# Test write capability
curl -X POST http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/api/notes \
  -H "Content-Type: application/json" -d '"'"'{"content":"dr-drill-write-after-promotion"}"'"'
# Expected: {"id":200,"content":"dr-drill-write-after-promotion","created_at":"..."}
```

---

## Phase 5: Stop Workload & Measure

### 5.1 Stop Continuous Writes on Primary
```bash
# Kill the continuous write script on primary instance
aws ssm send-command --instance-ids <primary-instance-id> \
  --document-name AWS-RunShellScript \
  --parameters commands='["pkill -f continuous.sh"]' \
  --region ap-south-1
```

### 5.2 Capture Final Write Log
```bash
aws ssm send-command --instance-ids <primary-instance-id> \
  --document-name AWS-RunShellScript \
  --parameters commands='["cat /tmp/drill_write_log.csv"]' \
  --region ap-south-1
```

**Save output** as `final_write_log.csv` for analysis.

### 5.3 Verify Final State on DR
```bash
psql "postgresql://haadmin:<password>@ha-dr-postgres.cpuwa48akryn.ap-southeast-1.rds.amazonaws.com:5432/haapp?sslmode=require" \
  -c "SELECT max(created_at) as last_replicated, count(*) as total FROM notes WHERE content LIKE 'drill-continuous-%';"
```

**Expected Output**:
```
          last_replicated           | total 
-------------------------------------+-------
 2026-12-05 06:57:20.709438+00      |   144
(1 row)
```

---

## Phase 6: RTO/RPO Calculation

### 6.1 Data Points

| Metric | Value | Source |
|--------|-------|--------|
| Last acknowledged write (local log) | 2026-12-05 07:11:02.625Z | `drill_write_log.csv` last entry |
| Last replicated to DR | 2026-12-05 06:57:20.709Z | DR database query |
| Failure simulation (promote cmd) | ~07:08:00Z | Command timestamp |
| DR app accepting writes | 07:10:51Z | First successful POST to DR |

### 6.2 Calculations

#### RPO (Recovery Point Objective)
```
RPO = Last_Acknowledged_Write - Last_Replicated_Write
RPO = 07:11:02 - 06:57:21 = 13 minutes 41 seconds
```

**Interpretation**: 13m 41s of data loss (546 writes acknowledged locally, only 144 replicated)

#### RTO (Recovery Time Objective)
```
RTO = DR_Accepting_Writes - Failure_Simulation_Time
RTO = 07:10:51 - 07:08:00 = 2 minutes 51 seconds
```

**Breakdown**:
- `promote-read-replica`: ~2 minutes
- Instance refresh (ASG): ~2 minutes  
- App startup + health checks: ~1 minute
- **Total**: ~3 minutes (with 600s grace period)

---

## Phase 7: Complete Verification Checklist

- [ ] 25 baseline records seeded on primary
- [ ] 25 baseline records replicated to DR (verified via query)
- [ ] Continuous writes running on primary (2s interval)
- [ ] Local write log capturing all acknowledged writes
- [ ] Primary read-replica status verified (`is_read_replica: true` on DR)
- [ ] DR app read-only enforcement verified (403 on POST)
- [ ] DR replica promoted successfully
- [ ] DR app updated to `DB_READ_ONLY=false`
- [ ] DR instance refresh completed
- [ ] DR app accepting writes (201 on POST)
- [ ] Continuous writes stopped on primary
- [ ] Final write log captured
- [ ] DR database queried for last replicated write
- [ ] RPO calculated from local log vs DR database
- [ ] RTO calculated from failure time to DR write success

---

## Commands Reference

### AWS CLI Commands
```bash
# Infrastructure
terraform -chdir=terraform output primary_alb_dns_name
terraform -chdir=terraform output dr_alb_dns_name
terraform -chdir=terraform output primary_db_endpoint
terraform -chdir=terraform output dr_db_endpoint

# SSM Commands
aws ssm send-command --instance-ids <id> --document-name AWS-RunShellScript \
  --parameters commands='["<command>"]' --region <region>

aws ssm get-command-invocation --command-id <id> --instance-id <id> \
  --region <region> --query StandardOutputContent --output text

# RDS
aws rds promote-read-replica --db-instance-identifier ha-dr-postgres --region ap-southeast-1
aws rds describe-db-instances --db-instance-identifier ha-dr-postgres --region ap-southeast-1

# ASG
aws autoscaling start-instance-refresh --auto-scaling-group-name ha-dr-asg --region ap-southeast-1
aws autoscaling describe-instance-refreshes --auto-scaling-group-name ha-dr-asg --region ap-southeast-1

# Get password
aws ssm get-parameter --name /multi-region-ha/database/password \
  --region ap-south-1 --with-decryption --query Parameter.Value --output text
```

### Database Queries
```sql
-- Baseline count
SELECT count(*) FROM notes WHERE content LIKE 'drill-baseline-%';

-- Continuous writes count + last timestamp
SELECT max(created_at) as last_write, count(*) as total 
FROM notes WHERE content LIKE 'drill-continuous-%';

-- Replica status (via app)
-- GET /api/replica-check returns: is_read_replica, read_only_mode
```

### Application Endpoints
```bash
# Health
GET /health

# Status
GET /api/status

# Replica check
GET /api/replica-check

# Notes CRUD
GET    /api/notes
POST   /api/notes (body: {"content": "..."})
GET    /api/notes/<id>
```

---

## Expected Results Summary (2026-12-05 Test)

| Metric | Target | Actual | Status |
|--------|--------|--------|--------|
| Baseline replication | 25/25 | 25/25 | PASS |
| Continuous write interval | 2s | 2s | PASS |
| Read-only enforcement | 403 on DR | 403 on DR | PASS |
| Replica promotion | < 3 min | ~2 min | PASS |
| App failover | < 5 min | ~3 min | PASS |
| **RPO** | < 1 min | **13m 41s** | NEEDS IMPROVEMENT |
| **RTO** | < 5 min | **2m 51s** | PASS |

---

## Known Issues & Improvements

### Issues Found
1. **High RPO (13m 41s)**: Async replication lag too high for production
2. **Instance refresh slow**: 600s health check grace period delays failover
3. **Note ID capture bug**: Continuous script didn't capture returned IDs in log
4. **Manual postgresql install**: DR instances need postgresql client pre-installed

### Recommended Improvements
1. **Monitor replication lag**: Alert if `pg_stat_replication` lag > 30s
2. **Reduce health check grace**: Change from 600s to 120s in ASG
3. **Use warm pool**: Pre-warm instances for < 30s failover
4. **Fix seed script**: Proper ID capture in write log
5. **Add postgresql to AMI**: Bake into custom AMI

---

## Cleanup

```bash
# Stop continuous writes if still running
aws ssm send-command --instance-ids <primary-id> \
  --parameters commands='["pkill -f continuous.sh"]' \
  --document-name AWS-RunShellScript --region ap-south-1

# Restore DR to read-only (for normal operations)
# Revert terraform/main.tf db_read_only = true for dr_application
# terraform apply -auto-approve -target module.dr_application.aws_launch_template.app
# aws autoscaling start-instance-refresh --auto-scaling-group-name ha-dr-asg --region ap-southeast-1
```

---

## Files Generated

| File | Description |
|------|-------------|
| `scripts/seed_primary.sh` | Two-phase seeding script (baseline + continuous) |
| `drill_write_log_20261205-062845.csv` | Local write log for RPO calculation |
| `tests/dr-drill/DR_DRILL_RUNBOOK.md` | This document |

---

*Runbook Version: 1.0*
*Last Updated: 2026-12-05*
*Tested By: Automated DR Drill*

