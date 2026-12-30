#!/usr/bin/env python3
"""Inspect the Singapore replica immediately before promotion.

Usage:
    python scripts/drills/inspect_replica.py --evidence-dir results/drills/YYYYMMDD-abrupt

Read-only: queries the DR RDS instance, DR /api/replica-check, and DR /api/notes.
Writes replica-state-before-promotion.json and does not change AWS or data.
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
    "dr_region": "ap-southeast-1",
    "dr_db_id": "ha-dr-postgres",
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
        "availability_zone": db.get("AvailabilityZone"),
        "latest_restorable_time": db.get("LatestRestorableTime"),
    }


def build_notes_summary(notes):
    note_ids = []
    latest = None
    latest_key = None
    for note in notes:
        if not isinstance(note, dict):
            continue
        note_id = normalize_id(note.get("id"))
        if note_id is not None:
            note_ids.append(note_id)
        created_at = normalize_timestamp(note.get("created_at"))
        content = note.get("content")
        if isinstance(content, str) and len(content) > 200:
            content = content[:200]
        candidate = {
            "id": note_id,
            "content": content,
            "created_at": created_at,
        }
        key = (
            created_at or "",
            0 if isinstance(note_id, int) else 1,
            note_id if isinstance(note_id, int) else str(note_id),
        )
        if latest_key is None or key > latest_key:
            latest_key = key
            latest = candidate
    return {
        "note_count": len(note_ids),
        "note_ids": sorted(
            note_ids,
            key=lambda value: (0, value) if isinstance(value, int) else (1, str(value)),
        ),
        "latest_note": latest,
    }


def build_snapshot():
    dr_region = os.getenv("DR_REGION", DEFAULTS["dr_region"])
    dr_db_id = os.getenv("DR_DB_ID", DEFAULTS["dr_db_id"])
    dr_url = (os.getenv("DR_URL") or "").strip().rstrip("/")
    if not dr_url:
        raise RuntimeError("DR_URL is required")

    db = collect_db(dr_region, dr_db_id)
    replica_check = http_get(f"{dr_url}/api/replica-check")
    if replica_check.get("http_status") != 200 or not isinstance(
        replica_check.get("body"), dict
    ):
        raise RuntimeError(
            "DR /api/replica-check failed: "
            + str(
                replica_check.get("error")
                or f"HTTP {replica_check.get('http_status')}"
            )
        )
    notes_response = http_get(f"{dr_url}/api/notes")
    notes_body = notes_response.get("body")
    if notes_response.get("http_status") != 200 or not isinstance(notes_body, list):
        raise RuntimeError(
            "DR /api/notes failed: "
            + str(
                notes_response.get("error")
                or f"HTTP {notes_response.get('http_status')}"
            )
        )

    notes_summary = build_notes_summary(notes_body)
    return {
        "inspected_at_utc": utc_now(),
        "dr_region": dr_region,
        "dr_db_id": dr_db_id,
        "db": db,
        "replica_check": {
            "http_status": replica_check.get("http_status"),
            "body": replica_check.get("body"),
        },
        "notes": notes_summary,
    }


def write_snapshot(evidence_dir, snapshot):
    directory = Path(evidence_dir)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "replica-state-before-promotion.json"
    temp = directory / f".replica-state-before-promotion.json.tmp.{os.getpid()}"
    temp.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(temp, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--evidence-dir",
        required=True,
        help="Abrupt drill evidence directory",
    )
    args = parser.parse_args()
    try:
        snapshot = build_snapshot()
        output = write_snapshot(args.evidence_dir, snapshot)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    db = snapshot["db"]
    notes = snapshot["notes"]
    print(f"Replica state saved: {output}")
    print(
        f"DR database: {db['identifier']} status={db['status']} "
        f"replica_source={db['replica_source']}"
    )
    print(f"Replicated notes visible before promotion: {notes['note_count']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
