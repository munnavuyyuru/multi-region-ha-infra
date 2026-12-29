#!/usr/bin/env python3
"""Verify that every seed record in a CSV manifest is visible on Singapore."""
import argparse
import csv
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from datetime import datetime, timezone

def get_json(url):
    req = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=20) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError) as exc:
        raise RuntimeError(f"GET {url} failed: {exc}") from exc

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.getenv("DR_URL"), help="Singapore ALB base URL")
    drill_date = datetime.now(timezone.utc).strftime("%Y%m%d")
    parser.add_argument("--manifest", default=f"results/drills/{drill_date}/seed-manifest.csv")
    parser.add_argument("--out", default=f"results/drills/{drill_date}/replication-verification.json")
    args = parser.parse_args()
    if not args.url:
        parser.error("Provide --url or set DR_URL")

    manifest = Path(args.manifest)
    if not manifest.exists():
        raise RuntimeError(f"Manifest not found: {manifest}")

    with manifest.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise RuntimeError("Manifest contains no records")

    expected = {row["content"] for row in rows}
    run_ids = sorted({row["run_id"] for row in rows})

    base = args.url.rstrip("/")
    _, status = get_json(base + "/api/status")
    if status.get("database") != "connected" or status.get("region") != "ap-southeast-1":
        raise RuntimeError(f"Singapore application/database is not ready: {status}")

    _, replica = get_json(base + "/api/replica-check")
    if replica.get("is_read_replica") is not True:
        raise RuntimeError(f"Singapore database is not currently a read replica; expected pre-promotion standby: {replica}")
    if replica.get("read_only_mode") is not True:
        raise RuntimeError(f"Singapore app is not configured read-only as expected before failover: {replica}")

    _, notes = get_json(base + "/api/notes")
    visible = {item.get("content") for item in notes if isinstance(item, dict)}
    found = expected & visible
    missing = sorted(expected - visible)

    report = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "region": status.get("region"),
        "database": status.get("database"),
        "is_read_replica": replica.get("is_read_replica"),
        "read_only_mode": replica.get("read_only_mode"),
        "manifest": str(manifest),
        "run_ids": run_ids,
        "expected_records": len(expected),
        "replicated_records_found": len(found),
        "missing_records": missing,
        "all_seed_records_replicated": len(found) == len(expected)
    }
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(f"Singapore replica check: {len(found)}/{len(expected)} seed records found.")
    print(f"Report saved: {output}")
    if missing:
        print("Missing records:")
        for item in missing:
            print("  " + item)
        print("Replication is not yet fully caught up. Wait and run this verification again.")
        sys.exit(2)
    print("SUCCESS: all seed records are visible in Singapore.")
    print("Do not begin the DR drill until this verification succeeds.")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
