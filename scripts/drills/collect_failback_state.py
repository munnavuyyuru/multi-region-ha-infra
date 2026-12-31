#!/usr/bin/env python3
"""Collect post-failback AWS and application state into final-state.json.

Usage:
    python scripts/drills/collect_failback_state.py --evidence-dir results/drills/YYYYMMDD-failback

Read-only: queries AWS through the AWS CLI and the Mumbai application endpoints.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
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


def normalize_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        if text.endswith("Z"):
            parsed = datetime.fromisoformat(text[:-1] + "+00:00")
        else:
            parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    return parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def normalize_id(value):
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value


def clean_text(value, limit=400):
    text = " ".join(str(value).split())
    return text[:limit] if text else None


def run_aws(args):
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
            timeout=60,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("aws CLI was not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"AWS CLI timed out: {' '.join(args)}") from exc
    if result.returncode != 0:
        detail = clean_text(result.stderr or result.stdout or "no error output")
        raise RuntimeError(f"AWS CLI failed for {' '.join(args)}: {detail}")
    try:
        return json.loads(result.stdout or "{}")
    except ValueError as exc:
        raise RuntimeError(f"AWS CLI returned invalid JSON for {' '.join(args)}: {exc}")


def collect_asg(region, name):
    data = run_aws([
        "autoscaling", "describe-auto-scaling-groups",
        "--region", region, "--auto-scaling-group-names", name,
    ])
    groups = data.get("AutoScalingGroups") or []
    if not groups:
        raise RuntimeError(f"Auto Scaling group {name} was not found in {region}")
    group = groups[0]
    return {
        "name": group.get("AutoScalingGroupName") or name,
        "desired_capacity": group.get("DesiredCapacity"),
        "instances": [
            item.get("InstanceId")
            for item in group.get("Instances", [])
            if isinstance(item, dict) and item.get("InstanceId")
        ],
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
        "multi_az": db.get("MultiAZ"),
        "endpoint": db.get("Endpoint", {}).get("Address"),
    }


def collect_activation(region, name):
    data = run_aws(["ssm", "get-parameter", "--region", region, "--name", name])
    return (data.get("Parameter") or {}).get("Value")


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


def latest_canary(notes):
    candidates = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        content = note.get("content")
        if not isinstance(content, str) or not content.startswith("failback-canary-"):
            continue
        created_at = normalize_timestamp(note.get("created_at"))
        note_id = normalize_id(note.get("id"))
        candidates.append((created_at or "", note_id if isinstance(note_id, int) else -1, note_id, content, created_at))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, note_id, content, created_at = candidates[-1]
    return {"id": note_id, "content": content, "created_at": created_at}


def build_snapshot():
    primary_region = os.getenv("PRIMARY_REGION", DEFAULTS["primary_region"])
    dr_region = os.getenv("DR_REGION", DEFAULTS["dr_region"])
    primary_asg = os.getenv("PRIMARY_ASG", DEFAULTS["primary_asg"])
    dr_asg = os.getenv("DR_ASG", DEFAULTS["dr_asg"])
    primary_db = os.getenv("PRIMARY_DB", DEFAULTS["primary_db"])
    dr_db_id = os.getenv("DR_DB_ID", DEFAULTS["dr_db_id"])
    failback_db_id = os.getenv("FAILBACK_DB_ID", DEFAULTS["failback_db_id"])
    activation_param = os.getenv("DR_ACTIVATION_PARAM", DEFAULTS["dr_activation_param"])
    primary_url = (os.getenv("PRIMARY_URL") or "").strip().rstrip("/")
    if not primary_url:
        raise RuntimeError("PRIMARY_URL is required")

    mumbai_asg = collect_asg(primary_region, primary_asg)
    old_mumbai_db = collect_db(primary_region, primary_db)
    failback_db = collect_db(primary_region, failback_db_id)
    singapore_asg = collect_asg(dr_region, dr_asg)
    singapore_db = collect_db(dr_region, dr_db_id)
    activation_value = collect_activation(dr_region, activation_param)

    health = http_get(f"{primary_url}/health")
    replica_check = http_get(f"{primary_url}/api/replica-check")
    notes_response = http_get(f"{primary_url}/api/notes")

    note_ids = None
    canary = None
    notes_error = notes_response.get("error")
    notes_body = notes_response.get("body")
    if notes_response.get("http_status") == 200 and isinstance(notes_body, list):
        ids = [
            normalize_id(item.get("id"))
            for item in notes_body
            if isinstance(item, dict) and item.get("id") is not None
        ]
        ids.sort(key=lambda value: (0, value) if isinstance(value, int) else (1, str(value)))
        note_ids = ids
        canary = latest_canary(notes_body)
    elif notes_response.get("http_status") != 200:
        notes_error = clean_text(
            f"GET /api/notes returned HTTP {notes_response.get('http_status')}"
        )

    return {
        "collected_at_utc": utc_now(),
        "primary_region": primary_region,
        "dr_region": dr_region,
        "mumbai": {
            "region": primary_region,
            "asg_name": mumbai_asg["name"],
            "asg_desired_capacity": mumbai_asg["desired_capacity"],
            "asg_instances": mumbai_asg["instances"],
            "old_db_identifier": primary_db,
            "old_db_status": old_mumbai_db["status"],
            "db_identifier": failback_db["identifier"],
            "db_status": failback_db["status"],
            "db_replica_source": failback_db["replica_source"],
            "db_multi_az": failback_db["multi_az"],
            "db_endpoint": failback_db["endpoint"],
            "health_http_status": health.get("http_status"),
            "health_body": health.get("body"),
            "health_error": health.get("error"),
            "replica_check_http_status": replica_check.get("http_status"),
            "replica_check_body": replica_check.get("body"),
            "replica_check_error": replica_check.get("error"),
            "notes_http_status": notes_response.get("http_status"),
            "note_ids": note_ids,
            "notes_error": notes_error,
        },
        "singapore": {
            "region": dr_region,
            "asg_name": singapore_asg["name"],
            "asg_desired_capacity": singapore_asg["desired_capacity"],
            "asg_instances": singapore_asg["instances"],
            "db_identifier": singapore_db["identifier"],
            "db_status": singapore_db["status"],
            "db_replica_source": singapore_db["replica_source"],
            "activation_parameter": activation_param,
            "activation_value": activation_value,
        },
        "latest_failback_canary": canary,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", required=True)
    args = parser.parse_args()
    try:
        snapshot = build_snapshot()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    output_dir = Path(args.evidence_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "final-state.json"
    temp = output_dir / f".final-state.json.tmp.{os.getpid()}"
    temp.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(temp, output)
    print(f"Final state saved: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
