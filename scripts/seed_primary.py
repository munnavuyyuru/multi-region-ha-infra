#!/usr/bin/env python3
"""Insert 25 uniquely identifiable test notes through the Mumbai Flask API."""
import argparse
import csv
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

def request_json(url, method="GET", payload=None, timeout=15):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return response.status, (json.loads(body) if body else None)
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {url} returned HTTP {exc.code}: {body}") from exc
    except URLError as exc:
        raise RuntimeError(f"Cannot reach {url}: {exc}") from exc

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.getenv("PRIMARY_URL"), help="Mumbai ALB base URL, e.g. http://my-alb...elb.amazonaws.com")
    parser.add_argument("--count", type=int, default=25, choices=range(20, 31), metavar="20..30")
    parser.add_argument("--interval", type=float, default=0.25, help="Seconds between inserts (default: 0.25)")
    drill_date = datetime.now(timezone.utc).strftime("%Y%m%d")
    parser.add_argument("--out", default=f"results/drills/{drill_date}/seed-manifest.csv")
    args = parser.parse_args()

    if not args.url:
        parser.error("Provide --url or set PRIMARY_URL")
    base = args.url.rstrip("/")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    status_code, status = request_json(base + "/api/status")
    if status_code != 200 or status.get("database") != "connected":
        raise RuntimeError(f"Primary application/database is not ready: {status}")
    if status.get("region") != "ap-south-1":
        raise RuntimeError(f"Expected Mumbai ap-south-1, got region={status.get('region')!r}")

    _, replica = request_json(base + "/api/replica-check")
    if replica.get("is_read_replica") is not False or replica.get("read_only_mode") is not False:
        raise RuntimeError(f"Refusing to seed: endpoint does not look like a writable Mumbai primary: {replica}")

    run_id = "RTO-RPO-SEED-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    print(f"Connected to Mumbai primary. Run ID: {run_id}")
    print(f"Inserting {args.count} records. Manifest: {out}")

    fields = ["run_id", "sequence", "content", "client_sent_at_utc", "server_created_at"]
    written = 0
    mode = "a" if out.exists() else "w"
    with out.open(mode, newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        if mode == "w":
            writer.writeheader()
        for sequence in range(1, args.count + 1):
            content = f"{run_id}|SEED|{sequence:03d}|Synthetic DR test record {sequence:02d}"
            sent_at = utc_now()
            _, result = request_json(base + "/api/notes", method="POST", payload={"content": content})
            if not isinstance(result, dict) or result.get("content") != content or "id" not in result:
                raise RuntimeError(f"Unexpected insert response for sequence {sequence}: {result}")
            writer.writerow({
                "run_id": run_id,
                "sequence": sequence,
                "content": content,
                "client_sent_at_utc": sent_at,
                "server_created_at": result.get("created_at", "")
            })
            handle.flush()
            written += 1
            print(f"[{written:02d}/{args.count}] inserted note id={result['id']} at {sent_at}")
            if args.interval and sequence < args.count:
                time.sleep(args.interval)

    print(f"\nSUCCESS: {written} records acknowledged by the Mumbai application.")
    print(f"Keep this manifest safe; it is the evidence list for the later replication check: {out}")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
