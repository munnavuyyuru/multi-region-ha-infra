#!/usr/bin/env python3
"""Read-only preflight for the controlled failback drill.

Usage:
    python scripts/drills/failback_preflight.py --evidence-dir results/drills/YYYYMMDD-failback

Verifies that Singapore is active and writable, the old Mumbai primary is
fenced and stopped, and the new failback database identifier does not exist.
Writes preflight.json and exits 0 on pass, 2 on a failed check, 1 on error.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULTS = {
    "primary_region": "ap-south-1",
    "dr_region": "ap-southeast-1",
    "primary_asg": "ha-primary-asg",
    "dr_asg": "ha-dr-asg",
    "primary_db": "ha-primary-postgres",
    "dr_db_id": "ha-dr-postgres",
    "failback_db_id": "ha-primary-postgres-failback",
    "dr_activation_param": "/multi-region-ha/dr/active",
}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clean_text(value, limit=400):
    text = " ".join(str(value).split())
    return text[:limit] if text else ""


def run_aws(args, timeout=60):
    env = os.environ.copy()
    env["MSYS_NO_PATHCONV"] = "1"
    command = ["aws", *args, "--output", "json"]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
        )
    except FileNotFoundError:
        raise RuntimeError("aws CLI was not found on PATH")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"AWS CLI timed out: {' '.join(args)}")
    if result.returncode != 0:
        detail = clean_text(result.stderr or result.stdout or "no error output")
        raise RuntimeError(f"AWS CLI failed for {' '.join(args)}: {detail}")
    try:
        return json.loads(result.stdout or "{}")
    except ValueError as exc:
        raise RuntimeError(f"AWS CLI returned invalid JSON for {' '.join(args)}: {exc}")


def http_get(url):
    request = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=20) as response:
            status = response.status
            raw = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
    except (URLError, TimeoutError, OSError) as exc:
        return {"http_status": None, "body": None, "error": clean_text(exc)}
    result = {"http_status": status, "body": None}
    if raw:
        try:
            result["body"] = json.loads(raw)
        except ValueError:
            result["body"] = raw[:500]
            result["error"] = "Response body was not valid JSON"
    return result


def collect_asg(region, name):
    data = run_aws([
        "autoscaling", "describe-auto-scaling-groups",
        "--region", region, "--auto-scaling-group-names", name,
    ])
    groups = data.get("AutoScalingGroups") or []
    if not groups:
        raise RuntimeError(f"Auto Scaling group {name} was not found in {region}")
    group = groups[0]
    instances = [
        item.get("InstanceId")
        for item in group.get("Instances", [])
        if isinstance(item, dict) and item.get("InstanceId")
    ]
    return {
        "desired_capacity": group.get("DesiredCapacity"),
        "instances": instances,
    }


def collect_db(region, identifier):
    data = run_aws([
        "rds", "describe-db-instances",
        "--region", region, "--db-instance-identifier", identifier,
    ])
    instances = data.get("DBInstances") or []
    if not instances:
        raise RuntimeError(f"RDS instance {identifier} was not found in {region}")
    db = instances[0]
    return {
        "identifier": db.get("DBInstanceIdentifier") or identifier,
        "status": db.get("DBInstanceStatus"),
        "replica_source": db.get("ReadReplicaSourceDBInstanceIdentifier"),
    }


def db_exists(region, identifier):
    try:
        data = run_aws([
            "rds", "describe-db-instances",
            "--region", region, "--db-instance-identifier", identifier,
        ])
    except RuntimeError as exc:
        if "DBInstanceNotFound" in str(exc):
            return False
        raise
    return bool(data.get("DBInstances"))


def get_parameter(region, name):
    data = run_aws([
        "ssm", "get-parameter", "--region", region, "--name", name,
    ])
    return (data.get("Parameter") or {}).get("Value")


def add_check(checks, name, passed, detail):
    checks.append({
        "name": name,
        "status": "pass" if passed else "fail",
        "detail": clean_text(detail, 500),
    })


def build_preflight():
    primary_region = os.getenv("PRIMARY_REGION", DEFAULTS["primary_region"])
    dr_region = os.getenv("DR_REGION", DEFAULTS["dr_region"])
    primary_asg = os.getenv("PRIMARY_ASG", DEFAULTS["primary_asg"])
    dr_asg = os.getenv("DR_ASG", DEFAULTS["dr_asg"])
    primary_db = os.getenv("PRIMARY_DB", DEFAULTS["primary_db"])
    dr_db_id = os.getenv("DR_DB_ID", DEFAULTS["dr_db_id"])
    failback_db_id = os.getenv("FAILBACK_DB_ID", DEFAULTS["failback_db_id"])
    activation_param = os.getenv("DR_ACTIVATION_PARAM", DEFAULTS["dr_activation_param"])
    primary_url = (os.getenv("PRIMARY_URL") or "").strip().rstrip("/")
    dr_url = (os.getenv("DR_URL") or "").strip().rstrip("/")
    if not primary_url:
        raise RuntimeError("PRIMARY_URL is required")
    if not dr_url:
        raise RuntimeError("DR_URL is required")

    checks = []

    try:
        run_aws(["sts", "get-caller-identity"])
        add_check(checks, "aws_credentials", True, "AWS credentials accepted by STS")
    except Exception as exc:
        add_check(checks, "aws_credentials", False, str(exc))
        return checks

    try:
        mumbai_asg = collect_asg(primary_region, primary_asg)
        add_check(
            checks,
            "old_mumbai_asg_fenced",
            mumbai_asg["desired_capacity"] == 0,
            f"{primary_asg} desired capacity is {mumbai_asg['desired_capacity']}; "
            f"instances listed={len(mumbai_asg['instances'])}",
        )
    except Exception as exc:
        add_check(checks, "old_mumbai_asg_fenced", False, str(exc))

    try:
        mumbai_db = collect_db(primary_region, primary_db)
        add_check(
            checks,
            "old_mumbai_db_stopped",
            mumbai_db["status"] == "stopped",
            f"{primary_db} status is {mumbai_db['status']}",
        )
    except Exception as exc:
        add_check(checks, "old_mumbai_db_stopped", False, str(exc))

    try:
        singapore_asg = collect_asg(dr_region, dr_asg)
        add_check(
            checks,
            "singapore_asg_active",
            isinstance(singapore_asg["desired_capacity"], int)
            and singapore_asg["desired_capacity"] >= 1
            and len(singapore_asg["instances"]) >= 1,
            f"{dr_asg} desired capacity is {singapore_asg['desired_capacity']} "
            f"with {len(singapore_asg['instances'])} instance(s)",
        )
    except Exception as exc:
        add_check(checks, "singapore_asg_active", False, str(exc))

    try:
        singapore_db = collect_db(dr_region, dr_db_id)
        add_check(
            checks,
            "singapore_db_promoted",
            singapore_db["status"] == "available"
            and not singapore_db["replica_source"],
            f"{dr_db_id} status is {singapore_db['status']}, "
            f"replica_source={singapore_db['replica_source'] or 'none'}",
        )
    except Exception as exc:
        add_check(checks, "singapore_db_promoted", False, str(exc))

    try:
        activation = get_parameter(dr_region, activation_param)
        add_check(
            checks,
            "singapore_activation_enabled",
            activation == "true",
            f"{activation_param} is {activation!r}",
        )
    except Exception as exc:
        add_check(checks, "singapore_activation_enabled", False, str(exc))

    try:
        replica_check = http_get(f"{dr_url}/api/replica-check")
        body = replica_check.get("body")
        passed = (
            replica_check.get("http_status") == 200
            and isinstance(body, dict)
            and body.get("region") == dr_region
            and body.get("is_read_replica") is False
            and body.get("read_only_mode") is False
        )
        add_check(
            checks,
            "singapore_app_writable",
            passed,
            f"/api/replica-check HTTP {replica_check.get('http_status')}, body={body}",
        )
    except Exception as exc:
        add_check(checks, "singapore_app_writable", False, str(exc))

    try:
        dr_ready = http_get(f"{dr_url}/dr-ready")
        body = dr_ready.get("body")
        passed = (
            dr_ready.get("http_status") == 200
            and isinstance(body, dict)
            and body.get("status") == "ready"
        )
        add_check(
            checks,
            "singapore_dr_ready",
            passed,
            f"/dr-ready HTTP {dr_ready.get('http_status')}, body={body}",
        )
    except Exception as exc:
        add_check(checks, "singapore_dr_ready", False, str(exc))

    try:
        dr_health = http_get(f"{dr_url}/health")
        body = dr_health.get("body")
        passed = (
            dr_health.get("http_status") == 200
            and isinstance(body, dict)
            and body.get("status") == "healthy"
            and body.get("region") == dr_region
        )
        add_check(
            checks,
            "singapore_health",
            passed,
            f"/health HTTP {dr_health.get('http_status')}, body={body}",
        )
    except Exception as exc:
        add_check(checks, "singapore_health", False, str(exc))

    try:
        exists = db_exists(primary_region, failback_db_id)
        add_check(
            checks,
            "failback_db_absent",
            not exists,
            f"{failback_db_id} in {primary_region} "
            f"{'already exists' if exists else 'does not exist'}",
        )
    except Exception as exc:
        add_check(checks, "failback_db_absent", False, str(exc))

    # The old Mumbai ALB is expected to have no healthy targets while fenced.
    # This is informational only and does not fail the drill.
    try:
        health = http_get(f"{primary_url}/health")
        add_check(
            checks,
            "old_mumbai_unavailable",
            health.get("http_status") != 200,
            f"old Mumbai /health HTTP {health.get('http_status')}",
        )
    except Exception as exc:
        add_check(checks, "old_mumbai_unavailable", False, str(exc))

    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", required=True)
    args = parser.parse_args()

    output_dir = Path(args.evidence_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        checks = build_preflight()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    overall = "pass" if checks and all(item["status"] == "pass" for item in checks) else "fail"
    report = {
        "generated_at_utc": utc_now(),
        "overall": overall,
        "checks": checks,
    }
    output = output_dir / "preflight.json"
    temp = output_dir / f".preflight.json.tmp.{os.getpid()}"
    temp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(temp, output)

    for item in checks:
        label = "PASS" if item["status"] == "pass" else "FAIL"
        print(f"{label}  {item['name']:<32} {item['detail']}")
    print(f"Preflight written: {output}")
    return 0 if overall == "pass" else 2


if __name__ == "__main__":
    sys.exit(main())
