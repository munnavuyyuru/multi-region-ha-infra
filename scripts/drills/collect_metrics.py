#!/usr/bin/env python3
"""Collect post-failover AWS and application state into final-state.json.

Usage:
    python scripts/drills/collect_metrics.py --evidence-dir results/drills/YYYYMMDD

Read-only: queries AWS through the AWS CLI and the DR application endpoints.
It does not change resources, SSM parameters, database records, or DNS.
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
    "dr_activation_param": "/multi-region-ha/dr/active",
}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def normalize_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    parsed = None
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
        raise RuntimeError(f"AWS CLI returned invalid JSON for {' '.join(args)}") from exc


def collect_asg(region, asg_name):
    data = run_aws([
        "autoscaling",
        "describe-auto-scaling-groups",
        "--region",
        region,
        "--auto-scaling-group-names",
        asg_name,
    ])
    groups = data.get("AutoScalingGroups") or []
    if not groups:
        raise RuntimeError(f"Auto Scaling group {asg_name} was not found in {region}")
    group = groups[0]
    instances = [
        item.get("InstanceId")
        for item in group.get("Instances", [])
        if isinstance(item, dict) and item.get("InstanceId")
    ]
    return {
        "name": group.get("AutoScalingGroupName") or asg_name,
        "desired_capacity": group.get("DesiredCapacity"),
        "instances": instances,
    }


def collect_db(region, db_identifier):
    data = run_aws([
        "rds",
        "describe-db-instances",
        "--region",
        region,
        "--db-instance-identifier",
        db_identifier,
    ])
    instances = data.get("DBInstances") or []
    if not instances:
        raise RuntimeError(f"RDS instance {db_identifier} was not found in {region}")
    db = instances[0]
    return {
        "identifier": db.get("DBInstanceIdentifier") or db_identifier,
        "status": db.get("DBInstanceStatus"),
        "replica_source": db.get("ReadReplicaSourceDBInstanceIdentifier"),
    }


def http_get(url):
    req = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=20) as response:
            status = response.status
            raw = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
    except (URLError, TimeoutError, OSError) as exc:
        return {
            "http_status": None,
            "body": None,
            "error": clean_text(exc),
        }
    result = {"http_status": status, "body": None}
    if raw:
        try:
            result["body"] = json.loads(raw)
        except ValueError:
            result["body"] = raw[:500]
            result["error"] = "Response body was not valid JSON"
    return result


def collect_activation_parameter(region, parameter_name):
    data = run_aws([
        "ssm",
        "get-parameter",
        "--region",
        region,
        "--name",
        parameter_name,
    ])
    parameter = data.get("Parameter") or {}
    return parameter.get("Value")


def collect_canary(notes):
    candidates = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        content = note.get("content")
        if not isinstance(content, str) or not content.startswith("failover-canary-"):
            continue
        created_at = note.get("created_at")
        normalized_created = normalize_timestamp(created_at)
        try:
            parsed = datetime.fromisoformat(normalized_created[:-1] + "+00:00")
        except (TypeError, ValueError):
            parsed = datetime.min.replace(tzinfo=timezone.utc)
        note_id = normalize_id(note.get("id"))
        id_key = (0, note_id) if isinstance(note_id, int) else (1, str(note_id))
        candidates.append((parsed, id_key, note_id, content, normalized_created))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, note_id, content, created_at = candidates[-1]
    return {
        "id": note_id,
        "content": content,
        "created_at": created_at,
    }


def build_snapshot():
    primary_region = os.getenv("PRIMARY_REGION", DEFAULTS["primary_region"])
    dr_region = os.getenv("DR_REGION", DEFAULTS["dr_region"])
    primary_asg = os.getenv("PRIMARY_ASG", DEFAULTS["primary_asg"])
    dr_asg = os.getenv("DR_ASG", DEFAULTS["dr_asg"])
    primary_db = os.getenv("PRIMARY_DB", DEFAULTS["primary_db"])
    dr_db_id = os.getenv("DR_DB_ID", DEFAULTS["dr_db_id"])
    activation_param = os.getenv("DR_ACTIVATION_PARAM", DEFAULTS["dr_activation_param"])
    dr_url = (os.getenv("DR_URL") or "").strip().rstrip("/")
    if not dr_url:
        raise RuntimeError("DR_URL is required")

    mumbai_asg = collect_asg(primary_region, primary_asg)
    mumbai_db = collect_db(primary_region, primary_db)
    singapore_asg = collect_asg(dr_region, dr_asg)
    singapore_db = collect_db(dr_region, dr_db_id)
    activation_value = collect_activation_parameter(dr_region, activation_param)

    dr_ready = http_get(f"{dr_url}/dr-ready")
    replica_check = http_get(f"{dr_url}/api/replica-check")
    notes_response = http_get(f"{dr_url}/api/notes")

    notes_error = notes_response.get("error")
    recovered_note_ids = None
    latest_canary = None
    notes_body = notes_response.get("body")
    if notes_response.get("http_status") == 200 and isinstance(notes_body, list):
        ids = []
        for item in notes_body:
            if isinstance(item, dict) and item.get("id") is not None:
                ids.append(normalize_id(item.get("id")))
        ids.sort(key=lambda value: (0, value) if isinstance(value, int) else (1, str(value)))
        recovered_note_ids = ids
        latest_canary = collect_canary(notes_body)
    else:
        if notes_response.get("http_status") != 200:
            notes_error = clean_text(
                f"GET /api/notes returned HTTP {notes_response.get('http_status')}"
            )
        elif not isinstance(notes_body, list):
            notes_error = "GET /api/notes did not return a JSON list"

    return {
        "collected_at_utc": utc_now(),
        "primary_region": primary_region,
        "dr_region": dr_region,
        "mumbai": {
            "region": primary_region,
            "asg_name": mumbai_asg["name"],
            "asg_desired_capacity": mumbai_asg["desired_capacity"],
            "asg_instances": mumbai_asg["instances"],
            "db_identifier": mumbai_db["identifier"],
            "db_status": mumbai_db["status"],
            "db_replica_source": mumbai_db["replica_source"],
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
            "dr_ready_http_status": dr_ready.get("http_status"),
            "dr_ready_body": dr_ready.get("body"),
            "dr_ready_error": dr_ready.get("error"),
            "replica_check_http_status": replica_check.get("http_status"),
            "replica_check_body": replica_check.get("body"),
            "replica_check_error": replica_check.get("error"),
            "notes_http_status": notes_response.get("http_status"),
            "recovered_note_ids": recovered_note_ids,
            "notes_error": notes_error,
        },
        "latest_failover_canary": latest_canary,
    }


def write_snapshot(evidence_dir, snapshot):
    directory = Path(evidence_dir)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "final-state.json"
    temp = directory / f".final-state.json.tmp.{os.getpid()}"
    temp.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(temp, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--evidence-dir",
        required=True,
        help="Drill evidence directory containing events.jsonl and writer output",
    )
    args = parser.parse_args()
    try:
        snapshot = build_snapshot()
        output = write_snapshot(args.evidence_dir, snapshot)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    mumbai = snapshot["mumbai"]
    singapore = snapshot["singapore"]
    canary = snapshot["latest_failover_canary"]
    recovered = singapore["recovered_note_ids"]
    print(f"Final state saved: {output}")
    print(
        f"Mumbai: ASG {mumbai['asg_name']} desired={mumbai['asg_desired_capacity']}, "
        f"DB {mumbai['db_identifier']} status={mumbai['db_status']}"
    )
    print(
        f"Singapore: ASG {singapore['asg_name']} desired={singapore['asg_desired_capacity']}, "
        f"DB {singapore['db_identifier']} status={singapore['db_status']}, "
        f"replica_source={singapore['db_replica_source']}, "
        f"activation={singapore['activation_value']}, "
        f"/dr-ready HTTP {singapore['dr_ready_http_status']}"
    )
    if recovered is None:
        print(f"Recovered notes: unavailable ({singapore['notes_error']})")
    else:
        print(f"Recovered notes: {len(recovered)}")
    if canary:
        print(
            f"Latest failover canary: id={canary['id']} content={canary['content']} "
            f"created_at={canary['created_at']}"
        )
    else:
        print("Latest failover canary: not found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
