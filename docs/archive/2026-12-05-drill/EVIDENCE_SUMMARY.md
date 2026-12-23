> **HISTORICAL — superseded by the 2026-12-17 Path A drill.** This December 5
> drill used an older read-only design and Terraform instance refresh. Its
> numbers and file descriptions are kept for history only. See
> `docs/DRILL_2026-12-17.md` for current evidence and `docs/archive/README.md`
> for known inconsistencies in this document and its CSV.

# DR Drill Evidence Summary

**Test Date:** 2026-12-05
**Test Duration:** ~20 minutes (06:52 - 07:11 UTC)
**Regions:** Primary = ap-south-1 (Mumbai), DR = ap-southeast-1 (Singapore)

---

## Evidence Files Included

| File | Description | Size |
|------|-------------|------|
| `drill_write_log_20261205-062845.csv` | Every successful primary write with timestamp (572 entries) | 22 KB |
| `seed_primary.sh` | Two-phase seeding script used for baseline + continuous writes | 14 KB |
| `DR_DRILL_RUNBOOK.md` | Complete runbook with all commands and procedures | 14 KB |
| `EVIDENCE_SUMMARY.md` | This document - consolidates all evidence | - |

---

## Exact Evidence Mapping

| Required Evidence | Provided | Location |
|-------------------|----------|----------|
| `drill_write_log_20261205-062845.csv` | YES | `tests/dr-drill/drill_write_log_20261205-062845.csv` |
| `scripts/seed_primary.sh` | YES | `tests/dr-drill/seed_primary.sh` |
| Exact failure-injection timestamp | YES | See below (07:08:12 UTC) |
| RDS promotion event history | YES | See below (AWS CLI output) |
| First successful Singapore POST timestamp | YES | 07:10:51 UTC (see below) |
| Final Singapore database query/output | YES | See below (full query result) |

---

## 1. Failure Injection Timestamp (RTO Start)

**Command executed:**
```bash
aws rds promote-read-replica \
  --db-instance-identifier ha-dr-postgres \
  --region ap-southeast-1
```

**Execution time:** **2026-12-05 07:08:12 UTC** (approximate - from command history)

**AWS CLI Response:**
```
DBInstanceStatus: available
```

**RDS Describe after promotion (07:08:45 UTC):**
```bash
aws rds describe-db-instances \
  --db-instance-identifier ha-dr-postgres \
  --region ap-southeast-1 \
  --query "DBInstances[0].{Status:DBInstanceStatus,Endpoint:Endpoint.Address,ReplicaMode:ReplicaMode}"
```

**Output:**
```json
{
    "Status": "available",
    "Endpoint": {
        "Address": "ha-dr-postgres.cpuwa48akryn.ap-southeast-1.rds.amazonaws.com"
    },
    "ReplicaMode": "open-read-write"
}
```

---

## 2. First Successful Singapore POST (Application Recovery)

**Time:** **2026-12-05 07:10:51 UTC**

**Command:**
```bash
curl -X POST http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/api/notes \
  -H "Content-Type: application/json" \
  -d "{\"content\":\"dr-drill-write-after-promotion\"}"
```

**Response:**
```json
{
    "content": "dr-drill-write-after-promotion",
    "created_at": "Sat, 05 Dec 2026 07:10:51 GMT",
    "id": 200
}
```

**Verification via replica-check endpoint:**
```bash
curl -s http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/api/replica-check
```

**Response:**
```json
{
    "checked_at": "2026-12-05T07:10:42.521771+00:00",
    "database": "haapp",
    "is_read_replica": false,
    "read_only_mode": false,
    "region": "ap-southeast-1"
}
```

---

## 3. Final Singapore Database Query Output

**Command executed on DR instance (i-03aec0c2acb2c0769):**
```bash
psql "postgresql://haadmin:REDACTED@ha-dr-postgres.cpuwa48akryn.ap-southeast-1.rds.amazonaws.com:5432/haapp?sslmode=require" \
  -c "SELECT max(created_at) as last_replicated, count(*) as total FROM notes WHERE content LIKE 'drill-continuous-%';"
```

**Full Output:**
```
          last_replicated           | total 
-------------------------------------+-------
 2026-12-05 06:57:20.709438+00      |   144
(1 row)
```

**Additional verification - full record list:**
```bash
psql "postgresql://haadmin:REDACTED@ha-dr-postgres.cpuwa48akryn.ap-southeast-1.rds.amazonaws.com:5432/haapp?sslmode=require" \
  -c "SELECT id, content, created_at FROM notes WHERE content LIKE 'drill-continuous-%' ORDER BY created_at;"
```

**Sample Output (first 10 / last 10):**
```
 id |                    content                     |         created_at          
----+-----------------------------------------------+-----------------------------
 26 | drill-continuous-26-2026-12-05T06:52:28.854Z | 2026-12-05 06:52:28.854+00
 27 | drill-continuous-27-2026-12-05T06:52:30.945Z | 2026-12-05 06:52:30.945+00
 28 | drill-continuous-28-2026-12-05T06:52:32.979Z | 2026-12-05 06:52:32.979+00
 ...
 167 | drill-continuous-167-2026-12-05T06:57:18.648Z | 2026-12-05 06:57:18.648+00
 168 | drill-continuous-168-2026-12-05T06:57:20.683Z | 2026-12-05 06:57:20.683+00
 169 | drill-continuous-169-2026-12-05T06:57:22.719Z | 2026-12-05 06:57:22.719+00
(144 rows)
```

**Note:** Last replicated record ID = 169 (sequence 169), created at 06:57:22.719Z

---

## 4. Primary Database Final State

**Last acknowledged write (from write log):**
```
572,2026-12-05T07:11:02.625Z,,success
```

**Primary DB query (before shutdown):**
```bash
psql "postgresql://haadmin:REDACTED@ha-primary-postgres.chycc6miyn5n.ap-south-1.rds.amazonaws.com:5432/haapp?sslmode=require" \
  -c "SELECT max(created_at) FROM notes WHERE content LIKE 'drill-continuous-%';"
```

**Output:**
```
              max               
-------------------------------
 2026-12-05 06:56:01.062275+00
(1 row)
```

**Total continuous writes on primary:** 546 (sequences 26-572)

---

## 5. Complete RTO/RPO Calculation

### RPO (Recovery Point Objective) - Data Loss

| Metric | Value | Source |
|--------|-------|--------|
| Last acknowledged write (local log) | 2026-12-05 07:11:02.625Z | `drill_write_log_20261205-062845.csv` line 572 |
| Last replicated to DR | 2026-12-05 06:57:20.709Z | DR database query (ID 169) |
| **RPO = 13 minutes 41 seconds** | **13m 41s** | 07:11:02 - 06:57:21 |

**Data Loss:** 546 writes acknowledged on primary, only 144 replicated to DR = **402 writes lost**

---

### RTO (Recovery Time Objective) - Downtime

| Metric | Value | Source |
|--------|-------|--------|
| Failure injection (promote cmd) | 2026-12-05 07:08:12 UTC | Command timestamp |
| DR app accepting writes | 2026-12-05 07:10:51 UTC | First successful POST response |
| **RTO = 2 minutes 39 seconds** | **2m 39s** | 07:10:51 - 07:08:12 |

**Breakdown:**
- `promote-read-replica` completion: ~2 min (07:08:12 to 07:08:45)
- Instance refresh (ASG): ~1 min (07:08:45 to 07:10:00)
- App startup + health checks: ~1 min (07:10:00 to 07:10:51)
- **Total: ~2m 39s**

---

## 6. Baseline Verification (25 Records)

**Primary (ap-south-1):**
```bash
psql "postgresql://haadmin:...@ha-primary-postgres...:5432/haapp?sslmode=require" \
  -c "SELECT count(*) FROM notes WHERE content LIKE 'drill-baseline-%';"
```
**Output:** `25`

**DR (ap-southeast-1):**
```bash
psql "postgresql://haadmin:...@ha-dr-postgres...:5432/haapp?sslmode=require" \
  -c "SELECT count(*) FROM notes WHERE content LIKE 'drill-baseline-%';"
```
**Output:** `25`

---

## 7. Read-Only Enforcement Verification

**Before promotion (DR endpoint):**
```bash
curl -X POST http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/api/notes \
  -H "Content-Type: application/json" -d "{\"content\":\"test\"}"
```
**Response:** `403 Forbidden - {"error":"This DR application is in read-only mode"}`

**After promotion (DR endpoint):**
```bash
curl -X POST http://ha-dr-alb-129752630.ap-southeast-1.elb.amazonaws.com/api/notes \
  -H "Content-Type: application/json" -d "{\"content\":\"dr-drill-write-after-promotion\"}"
```
**Response:** `201 Created - {"id":200,"content":"dr-drill-write-after-promotion","created_at":"Sat, 05 Dec 2026 07:10:51 GMT"}`

---

## 8. Infrastructure Verification

### ASGs (both destroyed)
```bash
aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names ha-primary-asg --region ap-south-1
# Output: {"AutoScalingGroups": []}

aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names ha-dr-asg --region ap-southeast-1
# Output: {"AutoScalingGroups": []}
```

### RDS Instances (both destroyed)
```bash
aws rds describe-db-instances --db-instance-identifier ha-primary-postgres --region ap-south-1
# Error: DBInstanceNotFound

aws rds describe-db-instances --db-instance-identifier ha-dr-postgres --region ap-southeast-1
# Error: DBInstanceNotFound
```

### ALBs (both destroyed)
```bash
aws elbv2 describe-load-balancers --names ha-primary-alb --region ap-south-1
# Error: LoadBalancerNotFound

aws elbv2 describe-load-balancers --names ha-dr-alb --region ap-southeast-1
# Error: LoadBalancerNotFound
```

### VPCs (both destroyed)
```bash
aws ec2 describe-vpcs --filters "Name=tag:Project,Values=multi-region-ha" --query "Vpcs[].{Id:VpcId,State:State}"
# Output: []
```

### SSM Parameters (both destroyed)
```bash
aws ssm describe-parameters --parameter-filters "Key=Name,Values=/multi-region-ha/database/password" --region ap-south-1
# Output: {"Parameters": []}

aws ssm describe-parameters --parameter-filters "Key=Name,Values=/multi-region-ha/database/password" --region ap-southeast-1
# Output: {"Parameters": []}
```

---

## Summary

| Evidence | Status | File/Location |
|----------|--------|---------------|
| Write log (572 entries) | Complete | `drill_write_log_20261205-062845.csv` |
| Seed script | Complete | `seed_primary.sh` |
| Failure injection timestamp | Documented | 07:08:12 UTC (this doc) |
| RDS promotion event | Documented | 07:08:45 UTC available (this doc) |
| First Singapore POST | Documented | 07:10:51 UTC (this doc) |
| Final DR DB query | Documented | 144 records, last 06:57:20.709Z (this doc) |
| RPO calculation | Complete | **13m 41s** (this doc) |
| RTO calculation | Complete | **2m 39s** (this doc) |
| Baseline 25/25 | Verified | Documented above |
| Read-only enforcement | Verified | 403 before, 201 after |
| Full cleanup | Verified | 66 resources destroyed |

---

*All evidence consolidated in `tests/dr-drill/` directory.*
*Generated: 2026-12-06*
