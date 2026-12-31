#!/usr/bin/env python3
"""Compare notes between the active source and the failback target.

Usage:
    python scripts/drills/verify_reconciliation.py \
        --source-url http://dr-alb --target-url http://mumbai-alb \
        --writer-log results/drills/YYYYMMDD-failback/continuous-writes.jsonl \
        --out results/drills/YYYYMMDD-failback/reconciliation-before-promotion.json

Use --save-source-snapshot before fencing Singapore, then compare the promoted
Mumbai target against that snapshot with --source-snapshot.

Exit codes: 0 exact match, 2 mismatch or missing acknowledged write, 1 error.
"""
import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def normalize_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return value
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
            return text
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


def fetch_notes(url):
    base = url.rstrip("/")
    request = Request(f"{base}/api/notes", headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=20) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GET {base}/api/notes returned HTTP {exc.code}: {detail[:300]}")
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"GET {base}/api/notes failed: {exc}")
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"GET {base}/api/notes returned invalid JSON: {exc}")
    if not isinstance(body, list):
        raise RuntimeError("GET /api/notes did not return a JSON list")
    return body


def normalize_notes(notes):
    indexed = {}
    for item in notes:
        if not isinstance(item, dict):
            raise RuntimeError("note entry is not a JSON object")
        note_id = normalize_id(item.get("id"))
        if note_id is None:
            raise RuntimeError("note entry is missing id")
        key = str(note_id)
        if key in indexed:
            raise RuntimeError(f"duplicate note id in API response: {note_id}")
        indexed[key] = {
            "id": note_id,
            "content": item.get("content"),
            "created_at": normalize_timestamp(item.get("created_at")),
        }
    ordered = sorted(
        indexed.values(),
        key=lambda note: (
            0 if isinstance(note["id"], int) else 1,
            note["id"] if isinstance(note["id"], int) else str(note["id"]),
        ),
    )
    return ordered


def notes_checksum(notes):
    canonical = json.dumps(
        notes, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def read_writer_log(path):
    result = {
        "present": False,
        "end_present": False,
        "acknowledged_count": 0,
        "rejected_count": 0,
        "acknowledged_note_ids": [],
    }
    if not path:
        return result
    log_path = Path(path)
    if not log_path.exists():
        return result
    result["present"] = True
    acknowledged_ids = []
    rejected = 0
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "end":
            result["end_present"] = True
        if event.get("event") != "request":
            continue
        status = str(event.get("status"))
        note_id = normalize_id(event.get("note_id"))
        if status == "201" and note_id is not None:
            acknowledged_ids.append(note_id)
        else:
            rejected += 1
    result["acknowledged_count"] = len(acknowledged_ids)
    result["rejected_count"] = rejected
    result["acknowledged_note_ids"] = acknowledged_ids
    return result


def write_json(path, data):
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.parent / f".{output.name}.tmp.{os.getpid()}"
    temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(temp, output)


def compare_notes(source_notes, target_notes, writer_log=None):
    source = normalize_notes(source_notes)
    target = normalize_notes(target_notes)
    source_by_id = {str(note["id"]): note for note in source}
    target_by_id = {str(note["id"]): note for note in target}

    missing = []
    mismatched = []
    for key, source_note in source_by_id.items():
        target_note = target_by_id.get(key)
        if target_note is None:
            missing.append(source_note["id"])
        elif target_note != source_note:
            mismatched.append({
                "id": source_note["id"],
                "source": source_note,
                "target": target_note,
            })
    extra = [
        target_note["id"]
        for key, target_note in target_by_id.items()
        if key not in source_by_id
    ]

    writer = read_writer_log(writer_log) if writer_log else read_writer_log(None)
    missing_acknowledged = []
    for note_id in writer["acknowledged_note_ids"]:
        if str(note_id) not in target_by_id and note_id not in missing_acknowledged:
            missing_acknowledged.append(note_id)

    source_checksum = notes_checksum(source)
    target_checksum = notes_checksum(target)
    match = (
        not missing
        and not extra
        and not mismatched
        and not missing_acknowledged
        and source_checksum == target_checksum
    )
    return {
        "checked_at_utc": utc_now(),
        "match": match,
        "source": {
            "note_count": len(source),
            "checksum_sha256": source_checksum,
        },
        "target": {
            "note_count": len(target),
            "checksum_sha256": target_checksum,
        },
        "missing_in_target": missing,
        "extra_in_target": extra,
        "content_mismatches": mismatched,
        "writer_log": {
            "present": writer["present"],
            "end_present": writer["end_present"],
            "acknowledged_count": writer["acknowledged_count"],
            "rejected_count": writer["rejected_count"],
            "acknowledged_missing_in_target": missing_acknowledged,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source-url", help="Active source application base URL")
    source.add_argument("--source-snapshot", help="Saved raw /api/notes JSON snapshot")
    parser.add_argument("--target-url", required=True, help="Failback target application base URL")
    parser.add_argument("--writer-log", help="continuous-writes.jsonl from the source workload")
    parser.add_argument("--out", required=True, help="Reconciliation JSON output path")
    parser.add_argument("--save-source-snapshot", help="Write raw source notes JSON here")
    args = parser.parse_args()

    try:
        if args.source_url:
            source_notes = fetch_notes(args.source_url)
            source_label = args.source_url.rstrip("/")
            source_kind = "url"
            if args.save_source_snapshot:
                write_json(args.save_source_snapshot, source_notes)
        else:
            snapshot_path = Path(args.source_snapshot)
            source_notes = json.loads(snapshot_path.read_text(encoding="utf-8"))
            if not isinstance(source_notes, list):
                raise RuntimeError("source snapshot did not contain a JSON list")
            source_label = str(snapshot_path)
            source_kind = "snapshot"

        target_notes = fetch_notes(args.target_url)
        report = compare_notes(source_notes, target_notes, args.writer_log)
        report["source"]["kind"] = source_kind
        report["source"]["location"] = source_label
        report["target"]["location"] = args.target_url.rstrip("/")
        write_json(args.out, report)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Reconciliation saved: {args.out}")
    print(
        f"source={report['source']['note_count']} notes "
        f"target={report['target']['note_count']} notes "
        f"match={str(report['match']).lower()}"
    )
    if not report["match"]:
        print(
            "Mismatch: "
            f"missing={len(report['missing_in_target'])} "
            f"extra={len(report['extra_in_target'])} "
            f"mismatched={len(report['content_mismatches'])} "
            "acknowledged_missing="
            f"{len(report['writer_log']['acknowledged_missing_in_target'])}",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
