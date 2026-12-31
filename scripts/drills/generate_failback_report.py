#!/usr/bin/env python3
"""Calculate timings, reconciliation, and completeness for a failback drill.

Usage:
    python scripts/drills/generate_failback_report.py --evidence-dir results/drills/YYYYMMDD-failback

Reads the evidence files in the given directory and writes report.json.
Does not call AWS or modify application state.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

MODE = "failback"
REQUIRED_EVENTS = [
    "failback_started",
    "preflight_passed",
    "replica_provision_started",
    "replica_provisioned",
    "target_app_read_only_ready",
    "target_pre_promotion_write_blocked",
    "writer_stopped",
    "replica_state_inspected",
    "reconciliation_pre_promotion_verified",
    "source_fence_started",
    "source_fenced",
    "promotion_started",
    "promotion_ready",
    "source_db_stopped",
    "activation_disabled",
    "target_writable_verified",
    "reconciliation_post_promotion_verified",
    "mumbai_canary_created",
    "mumbai_canary_readback_verified",
    "final_state_collected",
]


class EvidenceError(Exception):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_timestamp(value):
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
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_timestamp(value):
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def seconds_between(later, earlier):
    if later is None or earlier is None:
        return None
    return round((later - earlier).total_seconds(), 3)


def minutes_from_seconds(value):
    if value is None:
        return None
    return round(value / 60.0, 2)


def normalize_id(value):
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value


def read_json(path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvidenceError(f"{path.name}: {exc}")


def read_jsonl(path):
    if not path.exists():
        return None
    events = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except ValueError as exc:
                    raise EvidenceError(f"{path.name}:{line_number}: {exc}")
                if not isinstance(value, dict):
                    raise EvidenceError(f"{path.name}:{line_number}: event is not an object")
                events.append(value)
    except OSError as exc:
        raise EvidenceError(f"{path.name}: {exc}")
    return events


def first_event(events, name):
    for event in events:
        if event.get("event") == name:
            return event
    return None


def event_time(events, name):
    event = first_event(events, name)
    if event is None:
        return None
    return parse_timestamp(event.get("at_utc"))


def writer_summary(writer_events):
    if writer_events is None:
        return None
    start_present = any(event.get("event") == "start" for event in writer_events)
    end = next((event for event in writer_events if event.get("event") == "end"), None)
    acknowledged = []
    rejected = 0
    for event in writer_events:
        if event.get("event") != "request":
            continue
        note_id = normalize_id(event.get("note_id"))
        if str(event.get("status")) == "201" and note_id is not None:
            acknowledged.append(note_id)
        else:
            rejected += 1
    return {
        "start_present": start_present,
        "end_present": end is not None,
        "end_reason": end.get("reason") if end else None,
        "eligible": start_present and end is not None,
        "acknowledged_note_ids": acknowledged,
        "rejected_count": rejected,
    }


def timestamp_for_event(events, name):
    event = first_event(events, name)
    if event is None:
        return None, None
    return event.get("at_utc"), parse_timestamp(event.get("at_utc"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", required=True)
    args = parser.parse_args()

    evidence_dir = Path(args.evidence_dir)
    if not evidence_dir.is_dir():
        print(f"ERROR: evidence directory not found: {evidence_dir}", file=sys.stderr)
        return 1

    try:
        events = read_jsonl(evidence_dir / "events.jsonl")
        if events is None:
            raise EvidenceError("events.jsonl is missing")
        writer_events = read_jsonl(evidence_dir / "continuous-writes.jsonl")
        replica_snapshot = read_json(evidence_dir / "replica-state-before-promotion.json")
        pre_reconciliation = read_json(evidence_dir / "reconciliation-before-promotion.json")
        post_reconciliation = read_json(evidence_dir / "reconciliation-after-promotion.json")
        final_state = read_json(evidence_dir / "final-state.json")
    except EvidenceError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    event_names = {event.get("event") for event in events}
    missing_events = [name for name in REQUIRED_EVENTS if name not in event_names]
    writer = writer_summary(writer_events)

    completeness_checks = []

    def add_check(name, passed, detail):
        completeness_checks.append({"name": name, "passed": bool(passed), "detail": detail})

    add_check(
        "events_required_markers",
        not missing_events,
        "all required markers present" if not missing_events else f"missing: {', '.join(missing_events)}",
    )
    add_check(
        "writer_log_start_and_end",
        bool(writer and writer["eligible"]),
        "writer log has start and end events" if writer and writer["eligible"] else "writer log missing start or end event",
    )

    replica_ok = False
    replica_detail = "replica-state-before-promotion.json is missing"
    if isinstance(replica_snapshot, dict):
        db = replica_snapshot.get("db") or {}
        replica_body = (replica_snapshot.get("replica_check") or {}).get("body") or {}
        replica_ok = (
            db.get("status") == "available"
            and bool(db.get("replica_source"))
            and replica_body.get("is_read_replica") is True
        )
        replica_detail = (
            f"db status={db.get('status')}, replica_source={db.get('replica_source')}, "
            f"is_read_replica={replica_body.get('is_read_replica')}"
        )
    add_check("replica_state_before_promotion", replica_ok, replica_detail)

    pre_match = bool(isinstance(pre_reconciliation, dict) and pre_reconciliation.get("match") is True)
    add_check(
        "pre_promotion_reconciliation",
        pre_match,
        "source and target notes matched before promotion"
        if pre_match
        else "pre-promotion reconciliation missing or mismatched",
    )
    post_match = bool(isinstance(post_reconciliation, dict) and post_reconciliation.get("match") is True)
    add_check(
        "post_promotion_reconciliation",
        post_match,
        "promoted target matched the pre-fence source snapshot"
        if post_match
        else "post-promotion reconciliation missing or mismatched",
    )

    final_ok = False
    final_detail = "final-state.json is missing"
    if isinstance(final_state, dict):
        mumbai = final_state.get("mumbai") or {}
        singapore = final_state.get("singapore") or {}
        replica_check = mumbai.get("replica_check_body") or {}
        final_ok = (
            mumbai.get("db_status") == "available"
            and not mumbai.get("db_replica_source")
            and mumbai.get("old_db_status") == "stopped"
            and mumbai.get("notes_http_status") == 200
            and replica_check.get("is_read_replica") is False
            and singapore.get("db_status") == "stopped"
            and str(singapore.get("activation_value")).lower() == "false"
            and singapore.get("asg_desired_capacity") == 0
        )
        final_detail = (
            f"mumbai db={mumbai.get('db_status')}, old_db={mumbai.get('old_db_status')}, "
            f"singapore db={singapore.get('db_status')}, activation={singapore.get('activation_value')}, "
            f"singapore desired={singapore.get('asg_desired_capacity')}"
        )
    add_check("final_state", final_ok, final_detail)

    missing_checks = [item["name"] for item in completeness_checks if not item["passed"]]
    complete = not missing_checks

    fence_at_text, fence_at = timestamp_for_event(events, "source_fence_started")
    promotion_started_text, promotion_started = timestamp_for_event(events, "promotion_started")
    promotion_ready_text, promotion_ready = timestamp_for_event(events, "promotion_ready")
    canary_event = first_event(events, "mumbai_canary_created")
    canary_at = None
    if canary_event:
        canary_at = parse_timestamp(canary_event.get("canary_created_at"))
        if canary_at is None:
            canary_at = parse_timestamp(canary_event.get("at_utc"))
    if canary_at is None and isinstance(final_state, dict):
        canary = final_state.get("latest_failback_canary") or {}
        canary_at = parse_timestamp(canary.get("created_at"))
    canary_text = format_timestamp(canary_at)

    failback_rto = seconds_between(canary_at, fence_at)
    promotion_duration = seconds_between(promotion_ready, promotion_started)

    acknowledged_ids = writer["acknowledged_note_ids"] if writer else []
    final_note_ids = []
    if isinstance(final_state, dict):
        final_note_ids = [
            normalize_id(value)
            for value in ((final_state.get("mumbai") or {}).get("note_ids") or [])
        ]
    final_note_set = {str(value) for value in final_note_ids}
    missing_acknowledged = [
        note_id for note_id in acknowledged_ids if str(note_id) not in final_note_set
    ]
    lost_acknowledged = []
    seen_lost = set()
    for note_id in missing_acknowledged:
        if str(note_id) not in seen_lost:
            seen_lost.add(str(note_id))
            lost_acknowledged.append(note_id)
    acknowledged_total = len(acknowledged_ids)
    recovered_total = acknowledged_total - len(lost_acknowledged)
    completeness_percent = (
        round(recovered_total / acknowledged_total * 100.0, 2)
        if acknowledged_total
        else None
    )

    def event_iso(name):
        text, _ = timestamp_for_event(events, name)
        return text

    start_event = first_event(events, "failback_started") or {}
    pre_source = pre_reconciliation.get("source") if isinstance(pre_reconciliation, dict) else {}
    pre_target = pre_reconciliation.get("target") if isinstance(pre_reconciliation, dict) else {}
    post_source = post_reconciliation.get("source") if isinstance(post_reconciliation, dict) else {}
    post_target = post_reconciliation.get("target") if isinstance(post_reconciliation, dict) else {}

    final_mumbai = (final_state or {}).get("mumbai") or {}
    final_singapore = (final_state or {}).get("singapore") or {}

    metrics = {
        "failback_rto_seconds": failback_rto,
        "failback_rto_minutes": minutes_from_seconds(failback_rto),
        "promotion_duration_seconds": promotion_duration,
        "promotion_duration_minutes": minutes_from_seconds(promotion_duration),
        "acknowledged_writes_during_preparation": acknowledged_total,
        "acknowledged_writes_recovered": recovered_total,
        "acknowledged_writes_lost": len(lost_acknowledged),
        "rejected_writes_during_preparation": writer["rejected_count"] if writer else None,
        "replication_completeness_percent": completeness_percent,
        "lost_acknowledged_note_ids": lost_acknowledged,
        "pre_promotion_source_notes": pre_source.get("note_count") if isinstance(pre_source, dict) else None,
        "pre_promotion_target_notes": pre_target.get("note_count") if isinstance(pre_target, dict) else None,
        "post_promotion_reference_notes": post_source.get("note_count") if isinstance(post_source, dict) else None,
        "post_promotion_target_notes": post_target.get("note_count") if isinstance(post_target, dict) else None,
        "pre_promotion_checksum_sha256": pre_target.get("checksum_sha256") if isinstance(pre_target, dict) else None,
        "post_promotion_checksum_sha256": post_target.get("checksum_sha256") if isinstance(post_target, dict) else None,
        "pre_promotion_checksum_match": pre_match,
        "post_promotion_checksum_match": post_match,
        "mumbai_canary_note_id": (final_state or {}).get("latest_failback_canary", {}).get("id") if isinstance(final_state, dict) and isinstance(final_state.get("latest_failback_canary"), dict) else None,
    }

    timestamps = {
        "failback_started_utc": start_event.get("at_utc"),
        "preflight_passed_utc": event_iso("preflight_passed"),
        "replica_provisioned_utc": event_iso("replica_provisioned"),
        "target_read_only_ready_utc": event_iso("target_app_read_only_ready"),
        "writer_stopped_utc": event_iso("writer_stopped"),
        "pre_promotion_reconciliation_verified_utc": event_iso("reconciliation_pre_promotion_verified"),
        "source_fence_started_utc": fence_at_text,
        "source_fenced_utc": event_iso("source_fenced"),
        "promotion_started_utc": promotion_started_text,
        "promotion_ready_utc": promotion_ready_text,
        "source_db_stopped_utc": event_iso("source_db_stopped"),
        "activation_disabled_utc": event_iso("activation_disabled"),
        "target_writable_verified_utc": event_iso("target_writable_verified"),
        "post_promotion_reconciliation_verified_utc": event_iso("reconciliation_post_promotion_verified"),
        "mumbai_canary_write_utc": canary_text,
        "final_state_collected_utc": event_iso("final_state_collected"),
    }

    test_conditions = {
        "primary_region": start_event.get("primary_region"),
        "dr_region": start_event.get("dr_region"),
        "primary_url": start_event.get("primary_url"),
        "dr_url": start_event.get("dr_url"),
        "primary_asg": start_event.get("primary_asg"),
        "dr_asg": start_event.get("dr_asg"),
        "old_mumbai_db_id": start_event.get("primary_db"),
        "dr_db_id": start_event.get("dr_db_id"),
        "failback_db_id": start_event.get("failback_db_id"),
        "activation_parameter": start_event.get("activation_parameter"),
        "old_mumbai_database_reused": False,
        "old_mumbai_database_stopped": final_mumbai.get("old_db_status") == "stopped",
        "singapore_database_stopped": final_singapore.get("db_status") == "stopped",
        "singapore_asg_desired_capacity": final_singapore.get("asg_desired_capacity"),
        "activation_value_after_failback": final_singapore.get("activation_value"),
        "route53_traffic_switched": False,
        "failback_replica_multi_az": final_mumbai.get("db_multi_az"),
        "source_fenced_before_target_canary_write": (
            fence_at is not None and canary_at is not None and fence_at <= canary_at
        ),
        "writer_settings": {
            "acknowledged": acknowledged_total,
            "rejected": writer["rejected_count"] if writer else None,
            "end_reason": writer["end_reason"] if writer else None,
            "writes_target": "Singapore active application during failback replica catch-up",
        },
        "pre_promotion_reconciliation": pre_reconciliation,
        "post_promotion_reconciliation": post_reconciliation,
        "replica_state_before_promotion": replica_snapshot,
        "final_state": final_state,
    }

    caveats = []
    if not complete:
        failed_details = "; ".join(
            f"{item['name']}: {item['detail']}"
            for item in completeness_checks
            if not item["passed"]
        )
        caveats.append(
            "Missing or incomplete evidence: "
            + failed_details
            + ". Metrics and safety checks may be incomplete."
        )
    if fence_at is None or canary_at is None:
        caveats.append(
            "The source fence timestamp or Mumbai canary write timestamp is missing; "
            "failback RTO could not be calculated."
        )
    if lost_acknowledged:
        caveats.append(
            f"{len(lost_acknowledged)} acknowledged write(s) were not found on the promoted "
            "Mumbai database; review the reconciliation files before switching traffic."
        )
    caveats.append(
        "This failback drill ran on a disposable lab stack. The old Mumbai database was "
        "stopped and never reused; the replacement Mumbai database was copied from promoted Singapore."
    )
    caveats.append(
        "Reconciliation compares the notes table exposed through the API only. Other database "
        "objects or writes outside the API are not covered."
    )
    caveats.append(
        "Route 53 traffic was not switched by this workflow. Switching clients to Mumbai "
        "remains a separate explicit-approval step."
    )
    if final_mumbai.get("db_multi_az") is False:
        caveats.append(
            "The replacement Mumbai database is single-AZ. Enabling Multi-AZ for the restored "
            "primary remains a separate hardening step."
        )
    caveats.append(
        "The failback workflow stops writes and waits for exact reconciliation before fencing the "
        "source. It does not provide zero RPO for an unplanned outage."
    )

    report = {
        "drill_date": start_event.get("date"),
        "generated_at_utc": utc_now(),
        "mode": MODE,
        "test_conditions": test_conditions,
        "timestamps": timestamps,
        "metrics": metrics,
        "evidence_completeness": {
            "complete": complete,
            "checks": completeness_checks,
            "missing": missing_checks,
        },
        "caveats": caveats,
    }

    output = evidence_dir / "report.json"
    temp = evidence_dir / f".report.json.tmp.{os.getpid()}"
    temp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(temp, output)
    print(f"Report written: {output}")
    print(f"Complete: {str(complete).lower()}")
    if failback_rto is not None:
        print(f"Failback RTO: {failback_rto}s ({minutes_from_seconds(failback_rto)} min)")
    if promotion_duration is not None:
        print(f"Promotion duration: {promotion_duration}s ({minutes_from_seconds(promotion_duration)} min)")
    if acknowledged_total:
        print(
            f"Acknowledged writes recovered: {recovered_total}/{acknowledged_total} "
            f"({completeness_percent}%)"
        )
    return 0 if complete else 3


if __name__ == "__main__":
    sys.exit(main())
