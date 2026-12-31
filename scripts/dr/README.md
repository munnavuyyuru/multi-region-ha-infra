# Controlled failover scripts

For the end-to-end operator procedure, prerequisites, evidence expectations, and
failback constraints, start with [`docs/RUNBOOK.md`](../../docs/RUNBOOK.md).
These three scripts are the only supported way to fail over. Nothing here is
automatic, and nothing here is called by Terraform.

```
dr/
├── fence_primary.sh     stop Mumbai from writing (ASG -> 0, stop DB)
├── activate_dr.sh       enable DR writes, verify /dr-ready, prove a write works
├── switch_traffic.sh    move Route 53 traffic, behind an approval token
└── README.md
```

## Why health checks do not switch traffic

`terraform/route53.tf` creates two Route 53 health checks but **does not attach
them to the serving records**. A failover record pair with no health check
always answers with the `PRIMARY` record, so DNS changes only when a human
rewrites it.

Attaching the checks would make Route 53 switch in *both* directions: it would
fail back to Mumbai roughly 90 seconds after Mumbai's health check recovered,
even though Mumbai's database is a stale, diverged standalone. That is the
split-brain case this project forbids. The checks exist to publish
`HealthCheckStatus` metrics you can alarm on.

## Order of operations

```
1. confirm the outage (two independent signals, sustained)
2. review replica lag and accept the data-loss window
3. fence_primary.sh
4. aws rds promote-read-replica --db-instance-identifier ha-dr-postgres --region ap-southeast-1
5. activate_dr.sh
6. switch_traffic.sh --dry-run
7. switch_traffic.sh --to dr --approve SWITCH-TO-SINGAPORE
8. verify through the public name, record RTO and RPO
```

`activate_dr.sh` does **not** move traffic. `switch_traffic.sh` is the only
step that changes DNS.

## Environment

Fill these from Terraform before running anything:

```bash
cd terraform

export PRIMARY_ALB=$(terraform output -raw primary_alb_dns_name)
export PRIMARY_ALB_ZONE=$(terraform output -raw primary_alb_zone_id)
export DR_ALB=$(terraform output -raw dr_alb_dns_name)
export DR_ALB_ZONE=$(terraform output -raw dr_alb_zone_id)

# only needed by switch_traffic.sh
export ROUTE53_ZONE_ID=<public hosted zone id>
export ROUTE53_RECORD=app.example.com

cd ..
```

Optional overrides: `PRIMARY_REGION`, `PRIMARY_ASG`, `PRIMARY_DB`, `DR_REGION`,
`DR_DB_ID`, `DR_ACTIVATION_PARAM`.

## Failback

There is no automatic failback, and `switch_traffic.sh --to mumbai` refuses to
run unless Mumbai reports both `is_read_replica: false` and
`read_only_mode: false`. (The Route 53 switch path itself has not been exercised
against live Route 53 in this project; validate it with `--dry-run` first in a
dedicated drill.)

The controlled automated procedure is
`scripts/drills/run_failback_drill.sh --approve FAILBACK-YYYYMMDD` (see
[`docs/RUNBOOK.md`](../../docs/RUNBOOK.md)). It replaces the manual checklist:

1. leave the old Mumbai database stopped and fenced;
2. create a **new** Mumbai database (`ha-primary-postgres-failback`) as a
   cross-region read replica of promoted Singapore (the old identifier still
   holds the diverged data and is never reused);
3. compare the full notes table (IDs, content, normalized timestamps, SHA-256
   checksum) and every acknowledged writer note ID until exact match, including
   after promotion;
4. fence Singapore, promote the new Mumbai replica, stop the Singapore database,
   and set `/multi-region-ha/dr/active` back to `false`;
5. verify Mumbai is writable and the failback canary reads back;
6. only then switch traffic with `--to mumbai --approve SWITCH-TO-MUMBAI`.

The failback orchestrator never changes Route 53 traffic.
