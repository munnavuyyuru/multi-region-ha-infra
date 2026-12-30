#!/usr/bin/env python3
"""Calculate RTO, RPO, and evidence completeness for a drill report.

Usage:
    python scripts/drills/generate_report.py --evidence-dir results/drills/YYYYMMDD

Reads the evidence files in the given directory and writes report.json.
Does not call AWS or modify application state.
"""
import argparse
import csv
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

PLANNED_MODE = "planned_failover"
ABRUPT_MODE = "abrupt_failure_simulation"
MODE = PLANNED_MODE
PLANNED_PRE_REPORT_EVENTS = [
    "drill_started",
    "preflight_passed",
    "baseline_seeded",
    "replication_verified",
    "writer_started",
    "fence_started",
    "promotion_started",
    "promotion_ready",
    "fence_rechecked",
    "activation_started",
    "activation_completed",
    "writer_stopped",
    "final_state_collected",
]
ABRUPT_PRE_REPORT_EVENTS = [
    "drill_started",
    "preflight_passed",
    "baseline_seeded",
    "replication_verified",
    "writer_started",
    "last_acknowledged_recorded",
    "primary_healthy_snapshot",
    "failure_injected",
    "failure_detected",
    "primary_application_unavailable",
    "replica_state_inspected",
    "promotion_started",
    "promotion_ready",
    "activation_started",
    "activation_completed",
    "dr_canary_readback_verified",
    "writer_stopped",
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


def as_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no"):
            return False
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return default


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
                    event = json.loads(line)
                except ValueError as exc:
                    raise EvidenceError(
                        f"{path.name} line {line_number} is not valid JSON: {exc}"
                    ) from exc
                if not isinstance(event, dict):
                    raise EvidenceError(f"{path.name} line {line_number} is not a JSON object")
                events.append(event)
    except OSError as exc:
        raise EvidenceError(f"Could not read {path.name}: {exc}") from exc
    return events


def read_json(path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise EvidenceError(f"Could not read {path.name}: {exc}") from exc
    except ValueError as exc:
        raise EvidenceError(f"{path.name} is not valid JSON: {exc}") from exc


def read_manifest(path):
    if not path.exists():
        return None
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            return list(csv.DictReader(handle))
    except OSError as exc:
        raise EvidenceError(f"Could not read {path.name}: {exc}") from exc


def make_check(name, passed, detail):
    return {
        "name": name,
        "status": "pass" if passed else "fail",
        "detail": detail,
    }


def status_text(event):
    status = event.get("status")
    if status is None:
        return "unknown"
    return str(status)


def is_http_201(event):
    return status_text(event) == "201"


def is_acknowledged(event):
    return is_http_201(event) and event.get("note_id") is not None


def first_named_event(events, name):
    for event in events:
        if event.get("event") == name:
            return event
    return None


def build_report(evidence_dir):
    if not evidence_dir.is_dir():
        raise EvidenceError(f"Evidence directory not found: {evidence_dir}")

    events = read_jsonl(evidence_dir / "events.jsonl")
    writer_events = read_jsonl(evidence_dir / "continuous-writes.jsonl")
    manifest_rows = read_manifest(evidence_dir / "seed-manifest.csv")
    replication_report = read_json(evidence_dir / "replication-verification.json")
    final_state = read_json(evidence_dir / "final-state.json")
    replica_state = read_json(evidence_dir / "replica-state-before-promotion.json")

    events_list = events or []
    drill_started_event = first_named_event(events_list, "drill_started") or {}
    mode = drill_started_event.get("mode") or PLANNED_MODE
    if mode not in (PLANNED_MODE, ABRUPT_MODE):
        raise EvidenceError(f"Unsupported drill mode in events.jsonl: {mode}")
    writer_list = writer_events or []
    requests = [event for event in writer_list if event.get("event") == "request"]
    start_event = next((event for event in writer_list if event.get("event") == "start"), None)
    end_event = next((event for event in writer_list if event.get("event") == "end"), None)

    acknowledged = [event for event in requests if is_acknowledged(event)]
    failed = [event for event in requests if not is_http_201(event)]
    failed_by_status = Counter(status_text(event) for event in failed)
    acknowledged_total = len(acknowledged)
    never_accepted_total = len(requests) - acknowledged_total

    recovered_ids = None
    if isinstance(final_state, dict):
        singapore_state = final_state.get("singapore")
        if isinstance(singapore_state, dict):
            raw_ids = singapore_state.get("recovered_note_ids")
            if isinstance(raw_ids, list):
                recovered_ids = {
                    normalize_id(item) for item in raw_ids if item is not None
                }

    if recovered_ids is not None:
        replicated_events = [
            event
            for event in acknowledged
            if normalize_id(event.get("note_id")) in recovered_ids
        ]
        lost_events = [
            event
            for event in acknowledged
            if normalize_id(event.get("note_id")) not in recovered_ids
        ]
        replicated_count = len(replicated_events)
        lost_count = len(lost_events)
        completeness_percent = (
            None
            if acknowledged_total == 0
            else round(100.0 * replicated_count / acknowledged_total, 2)
        )
        lost_note_ids = sorted(
            {normalize_id(event.get("note_id")) for event in lost_events},
            key=lambda value: (0, value) if isinstance(value, int) else (1, str(value)),
        )
        lost_sequences = sorted(
            event.get("seq")
            for event in lost_events
            if isinstance(event.get("seq"), int)
        )
    else:
        replicated_events = []
        lost_events = []
        replicated_count = None
        lost_count = None
        completeness_percent = None
        lost_note_ids = []
        lost_sequences = []

    acknowledged_created = []
    missing_created_at = 0
    for event in acknowledged:
        parsed = parse_timestamp(event.get("created_at"))
        if parsed is None:
            missing_created_at += 1
        else:
            acknowledged_created.append(parsed)
    last_acknowledged_dt = max(acknowledged_created) if acknowledged_created else None

    recovered_created = []
    for event in replicated_events:
        parsed = parse_timestamp(event.get("created_at"))
        if parsed is not None:
            recovered_created.append(parsed)
    latest_recovered_dt = max(recovered_created) if recovered_created else None

    canary = final_state.get("latest_failover_canary") if isinstance(final_state, dict) else None
    canary_content = None
    canary_id = None
    first_dr_write_dt = None
    if (
        isinstance(canary, dict)
        and isinstance(canary.get("content"), str)
        and canary["content"].startswith("failover-canary-")
    ):
        canary_content = canary["content"]
        canary_id = normalize_id(canary.get("id"))
        first_dr_write_dt = parse_timestamp(canary.get("created_at"))

    def event_time(name):
        event = first_named_event(events_list, name)
        if not event:
            return None
        return parse_timestamp(event.get("at_utc"))

    fence_started_dt = event_time("fence_started")
    promotion_started_dt = event_time("promotion_started")
    promotion_ready_dt = event_time("promotion_ready")
    t0_healthy_dt = event_time("primary_healthy_snapshot")
    t1_failure_detected_dt = event_time("failure_detected")
    t2_unavailable_dt = event_time("primary_application_unavailable")
    t5_activation_dt = event_time("activation_completed")

    if mode == ABRUPT_MODE:
        rto_seconds = seconds_between(first_dr_write_dt, t1_failure_detected_dt)
    else:
        rto_seconds = seconds_between(first_dr_write_dt, fence_started_dt)
    last_ack_to_dr_seconds = seconds_between(first_dr_write_dt, last_acknowledged_dt)
    promotion_seconds = seconds_between(promotion_ready_dt, promotion_started_dt)
    last_ack_to_recovered_seconds = seconds_between(
        last_acknowledged_dt, latest_recovered_dt
    )

    if lost_count is None:
        rpo_seconds = None
    elif lost_count == 0:
        rpo_seconds = 0
    else:
        rpo_seconds = seconds_between(last_acknowledged_dt, latest_recovered_dt)

    checks = []
    if manifest_rows is None:
        checks.append(make_check(
            "seed_manifest_25_records",
            False,
            "seed-manifest.csv is missing",
        ))
    else:
        checks.append(make_check(
            "seed_manifest_25_records",
            len(manifest_rows) == 25,
            f"{len(manifest_rows)} row(s) in seed-manifest.csv (expected 25)",
        ))

    if replication_report is None:
        checks.append(make_check(
            "replication_verification_25_of_25",
            False,
            "replication-verification.json is missing",
        ))
    elif not isinstance(replication_report, dict):
        checks.append(make_check(
            "replication_verification_25_of_25",
            False,
            "replication-verification.json is not a JSON object",
        ))
    else:
        expected = replication_report.get("expected_records")
        found = replication_report.get("replicated_records_found")
        flag = replication_report.get("all_seed_records_replicated")
        passed = flag is True and expected == 25 and found == 25
        checks.append(make_check(
            "replication_verification_25_of_25",
            passed,
            (
                f"all_seed_records_replicated={flag}, "
                f"replicated_records_found={found}, expected_records={expected} "
                "(expected true and 25/25)"
            ),
        ))

    if writer_events is None:
        checks.append(make_check(
            "writer_log_start_and_end",
            False,
            "continuous-writes.jsonl is missing",
        ))
    else:
        has_start = start_event is not None
        has_end = end_event is not None
        checks.append(make_check(
            "writer_log_start_and_end",
            has_start and has_end,
            f"start event present={has_start}, end event present={has_end}, requests={len(requests)}",
        ))

    pre_report_events = (
        ABRUPT_PRE_REPORT_EVENTS if mode == ABRUPT_MODE else PLANNED_PRE_REPORT_EVENTS
    )
    present_event_names = {
        event.get("event") for event in events_list if isinstance(event.get("event"), str)
    }
    missing_markers = [
        name for name in pre_report_events if name not in present_event_names
    ]
    if events is None:
        checks.append(make_check(
            "events_required_markers",
            False,
            "events.jsonl is missing",
        ))
    elif "drill_failed" in present_event_names:
        checks.append(make_check(
            "events_required_markers",
            False,
            "events.jsonl contains drill_failed",
        ))
    else:
        checks.append(make_check(
            "events_required_markers",
            not missing_markers,
            (
                "All required pre-report markers are present"
                if not missing_markers
                else "Missing markers: " + ", ".join(missing_markers)
            ),
        ))

    if mode == ABRUPT_MODE:
        if replica_state is None:
            checks.append(make_check(
                "replica_state_before_promotion_present",
                False,
                "replica-state-before-promotion.json is missing",
            ))
        elif not isinstance(replica_state, dict):
            checks.append(make_check(
                "replica_state_before_promotion_present",
                False,
                "replica-state-before-promotion.json is not a JSON object",
            ))
        else:
            replica_db = replica_state.get("db")
            replica_check = replica_state.get("replica_check")
            replica_check_body = (
                replica_check.get("body") if isinstance(replica_check, dict) else None
            )
            is_read_replica = (
                replica_check_body.get("is_read_replica")
                if isinstance(replica_check_body, dict)
                else None
            )
            inspected_at = replica_state.get("inspected_at_utc")
            passed = (
                isinstance(replica_db, dict)
                and bool(inspected_at)
                and bool(replica_db.get("status"))
                and is_read_replica is True
            )
            checks.append(make_check(
                "replica_state_before_promotion_present",
                passed,
                (
                    f"inspected_at_utc={inspected_at}, "
                    f"db_status={replica_db.get('status') if isinstance(replica_db, dict) else None}, "
                    f"replica_source={replica_db.get('replica_source') if isinstance(replica_db, dict) else None}, "
                    f"is_read_replica={is_read_replica}"
                ),
            ))

    if final_state is None:
        checks.append(make_check(
            "final_state_present",
            False,
            "final-state.json is missing",
        ))
    elif not isinstance(final_state, dict):
        checks.append(make_check(
            "final_state_present",
            False,
            "final-state.json is not a JSON object",
        ))
    else:
        checks.append(make_check(
            "final_state_present",
            True,
            "final-state.json is present",
        ))

    complete = all(check["status"] == "pass" for check in checks)
    missing_checks = [
        check["name"] for check in checks if check["status"] != "pass"
    ]

    final_dict = final_state if isinstance(final_state, dict) else {}
    mumbai_state = final_dict.get("mumbai")
    if not isinstance(mumbai_state, dict):
        mumbai_state = {}
    singapore_state = final_dict.get("singapore")
    if not isinstance(singapore_state, dict):
        singapore_state = {}

    stop_deferred_event = first_named_event(events_list, "primary_db_stop_deferred")
    if stop_deferred_event is not None:
        deferred_value = stop_deferred_event.get(
            "deferred", stop_deferred_event.get("value")
        )
        primary_db_stop_deferred = as_bool(deferred_value, default=True)
    else:
        primary_db_stop_deferred = False

    if primary_db_stop_deferred:
        fence_method = (
            "Mumbai application ASG scaled to 0; primary RDS stop was refused while "
            "the read replica was attached and was completed after promotion"
        )
    else:
        fence_method = (
            "Mumbai application ASG scaled to 0; primary RDS stop requested before "
            "promotion and confirmed after promotion"
        )

    seed_run_ids = sorted({
        row.get("run_id")
        for row in (manifest_rows or [])
        if isinstance(row, dict) and row.get("run_id")
    })
    if not seed_run_ids and isinstance(replication_report, dict):
        run_ids = replication_report.get("run_ids")
        if isinstance(run_ids, list):
            seed_run_ids = [item for item in run_ids if isinstance(item, str)]

    timeline_utc = {}
    for event in events_list:
        name = event.get("event")
        if not isinstance(name, str) or name in timeline_utc:
            continue
        parsed_at = parse_timestamp(event.get("at_utc"))
        timeline_utc[name] = format_timestamp(parsed_at) if parsed_at else event.get("at_utc")

    failure_injected_dt = event_time("failure_injected")
    timestamps = {
        "t0_last_known_healthy_primary_state_utc": format_timestamp(t0_healthy_dt),
        "t1_failure_detected_utc": format_timestamp(t1_failure_detected_dt),
        "t2_primary_application_unavailable_utc": format_timestamp(t2_unavailable_dt),
        "t3_replica_promotion_started_utc": format_timestamp(promotion_started_dt),
        "t4_replica_promotion_completed_utc": format_timestamp(promotion_ready_dt),
        "t5_dr_write_activation_completed_utc": format_timestamp(t5_activation_dt),
        "t6_first_successful_dr_canary_write_utc": format_timestamp(first_dr_write_dt),
    }

    base_conditions = {
        "mode": mode,
        "primary_region": (
            drill_started_event.get("primary_region")
            or final_dict.get("primary_region")
            or mumbai_state.get("region")
        ),
        "dr_region": (
            drill_started_event.get("dr_region")
            or final_dict.get("dr_region")
            or singapore_state.get("region")
        ),
        "primary_url": drill_started_event.get("primary_url"),
        "dr_url": drill_started_event.get("dr_url"),
        "primary_asg": (
            drill_started_event.get("primary_asg") or mumbai_state.get("asg_name")
        ),
        "dr_asg": (
            drill_started_event.get("dr_asg") or singapore_state.get("asg_name")
        ),
        "primary_db": (
            drill_started_event.get("primary_db") or mumbai_state.get("db_identifier")
        ),
        "dr_db_id": (
            drill_started_event.get("dr_db_id") or singapore_state.get("db_identifier")
        ),
        "activation_parameter": (
            drill_started_event.get("activation_parameter")
            or singapore_state.get("activation_parameter")
        ),
        "route53_traffic_switched": False,
        "failback_performed": False,
        "seed_run_ids": seed_run_ids,
        "seed_manifest_rows": len(manifest_rows) if manifest_rows is not None else None,
        "seed_records_replicated_before_failover": (
            replication_report.get("replicated_records_found")
            if isinstance(replication_report, dict)
            else None
        ),
        "writer_base_url": start_event.get("base_url") if start_event else None,
        "writer_duration_seconds": (
            start_event.get("duration_seconds") if start_event else None
        ),
        "writer_end_reason": end_event.get("reason") if end_event else None,
        "promotion_started_utc": format_timestamp(promotion_started_dt),
        "promotion_ready_utc": format_timestamp(promotion_ready_dt),
        "first_dr_write_utc": format_timestamp(first_dr_write_dt),
        "canary_note_id": canary_id,
        "canary_content": canary_content,
        "final_primary_asg_desired_capacity": mumbai_state.get("asg_desired_capacity"),
        "final_primary_db_status": mumbai_state.get("db_status"),
        "final_dr_db_status": singapore_state.get("db_status"),
        "final_dr_db_replica_source": singapore_state.get("db_replica_source"),
        "final_dr_activation_value": singapore_state.get("activation_value"),
        "final_dr_ready_http_status": singapore_state.get("dr_ready_http_status"),
    }

    if mode == ABRUPT_MODE:
        replica_summary = None
        if isinstance(replica_state, dict):
            replica_db = replica_state.get("db")
            if not isinstance(replica_db, dict):
                replica_db = {}
            replica_check = replica_state.get("replica_check")
            replica_check_body = (
                replica_check.get("body") if isinstance(replica_check, dict) else None
            )
            replica_notes = replica_state.get("notes")
            if not isinstance(replica_notes, dict):
                replica_notes = {}
            replica_summary = {
                "inspected_at_utc": replica_state.get("inspected_at_utc"),
                "db_status": replica_db.get("status"),
                "db_replica_source": replica_db.get("replica_source"),
                "is_read_replica": (
                    replica_check_body.get("is_read_replica")
                    if isinstance(replica_check_body, dict)
                    else None
                ),
                "note_count": replica_notes.get("note_count"),
                "latest_note": replica_notes.get("latest_note"),
            }
        test_conditions = {
            **base_conditions,
            "workflow": "automated abrupt-failure simulation (scripts/drills/run_abrupt_drill.sh)",
            "failure_injection_method": (
                "Mumbai application ASG scaled directly to 0; primary RDS was not "
                "stopped or fenced before promotion"
            ),
            "primary_database_stopped_before_promotion": False,
            "simulation_scope": "controlled application-path failure, not an AWS regional outage",
            "abrupt_failure_simulated": True,
            "recovery_cleanup": (
                "Do not restart or route writes to the old Mumbai primary. Keep the "
                "evidence and destroy the disposable lab stack with terraform destroy; "
                "redeploy fresh to retry."
            ),
            "fault_injected_utc": format_timestamp(failure_injected_dt),
            "failure_detected_utc": format_timestamp(t1_failure_detected_dt),
            "primary_application_unavailable_utc": format_timestamp(t2_unavailable_dt),
            "activation_completed_utc": format_timestamp(t5_activation_dt),
            "replica_state_before_promotion": replica_summary,
            "notes": (
                "Controlled abrupt-failure simulation: the Mumbai application path was "
                "cut and Singapore was promoted without stopping or fencing the primary "
                "database first. No Route 53 traffic switch or failback was performed. "
                "This is not a real AWS regional outage."
            ),
        }
    else:
        test_conditions = {
            "workflow": "automated planned-failover drill (scripts/drills/run_drill.sh)",
            **base_conditions,
            "fence_method": fence_method,
            "primary_db_stop_deferred": primary_db_stop_deferred,
            "abrupt_failure_simulated": False,
            "fence_started_utc": format_timestamp(fence_started_dt),
            "notes": (
                "Graceful planned failover using ALB DNS names directly. No Route 53 "
                "traffic switch, failback, or abrupt-failure simulation was performed."
            ),
        }

    metrics = {
        "rto_seconds": rto_seconds,
        "rto_minutes": minutes_from_seconds(rto_seconds),
        "rpo_seconds": rpo_seconds,
        "rpo_records_lost": lost_count,
        "promotion_duration_seconds": promotion_seconds,
        "promotion_duration_minutes": minutes_from_seconds(promotion_seconds),
        "failed_requests_total": len(failed),
        "failed_requests_by_status": dict(sorted(failed_by_status.items())),
        "acknowledged_writes": acknowledged_total,
        "acknowledged_writes_replicated": replicated_count,
        "acknowledged_writes_lost": lost_count,
        "never_accepted_writes": never_accepted_total,
        "replication_completeness_percent": completeness_percent,
        "first_dr_write_utc": format_timestamp(first_dr_write_dt),
        "last_acknowledged_primary_write_utc": format_timestamp(last_acknowledged_dt),
        "latest_recovered_acknowledged_write_utc": format_timestamp(latest_recovered_dt),
        "last_acknowledged_to_first_dr_write_seconds": last_ack_to_dr_seconds,
        "last_acknowledged_to_first_dr_write_minutes": minutes_from_seconds(
            last_ack_to_dr_seconds
        ),
        "last_acknowledged_to_latest_recovered_write_seconds": last_ack_to_recovered_seconds,
        "last_acknowledged_to_latest_recovered_write_minutes": minutes_from_seconds(
            last_ack_to_recovered_seconds
        ),
        "lost_acknowledged_note_ids": lost_note_ids,
        "lost_acknowledged_sequences": lost_sequences,
    }

    if mode == ABRUPT_MODE:
        caveats = [
            (
                "This was a controlled abrupt-failure simulation, not a real AWS "
                "regional outage. Only the Mumbai application path was cut; the primary "
                "RDS instance was not stopped or fenced before promotion."
            ),
            (
                "RDS cross-region replication is asynchronous; the measured "
                "acknowledged-write loss and time gap apply only to this run and do not "
                "bound worst-case RPO."
            ),
            (
                "No Route 53 traffic switch and no failback to Mumbai were performed; "
                "the drill used the Singapore ALB DNS name directly."
            ),
        ]
    else:
        if lost_count == 0:
            graceful_result = (
                "The zero acknowledged-write loss observed here does not prove zero RPO "
                "during an abrupt regional failure or outage; RDS cross-region "
                "replication is asynchronous."
            )
        else:
            graceful_result = (
                "This graceful planned failover still lost acknowledged writes; the result "
                "does not bound worst-case RPO during an abrupt regional failure or outage, "
                "and RDS cross-region replication is asynchronous."
            )
        caveats = [
            (
                "This was a graceful planned failover with controlled primary fencing. "
                + graceful_result
            ),
            (
                "No Route 53 traffic switch and no failback to Mumbai were performed; the "
                "drill used the Singapore ALB DNS name directly."
            ),
        ]
    if first_dr_write_dt is None:
        caveats.append(
            "The latest failover-canary-* note created_at timestamp is missing or "
            "invalid; RTO and last-acknowledged-to-DR-write values could not be calculated."
        )
    if mode == ABRUPT_MODE:
        if t0_healthy_dt is None:
            caveats.append(
                "The primary_healthy_snapshot (T0) timestamp is missing; the last known "
                "healthy primary state could not be reported."
            )
        if t1_failure_detected_dt is None:
            caveats.append(
                "The failure_detected (T1) event timestamp is missing; RTO could not be calculated."
            )
        if t2_unavailable_dt is None:
            caveats.append(
                "The primary_application_unavailable (T2) event timestamp is missing."
            )
        if t5_activation_dt is None:
            caveats.append(
                "The activation_completed (T5) event timestamp is missing."
            )
    elif fence_started_dt is None:
        caveats.append(
            "The fence_started event timestamp is missing; RTO could not be calculated."
        )
    if promotion_started_dt is None or promotion_ready_dt is None:
        caveats.append(
            "Promotion start or ready timestamps are missing; promotion duration "
            "could not be calculated."
        )
    if recovered_ids is None:
        caveats.append(
            "Recovered DR note IDs are unavailable in final-state.json; acknowledged-write "
            "replication and RPO records could not be calculated."
        )
    elif acknowledged_total == 0:
        caveats.append(
            "No acknowledged continuous writes were recorded; replication completeness "
            "and RPO records cannot be meaningfully measured."
        )
    if missing_created_at:
        caveats.append(
            f"{missing_created_at} acknowledged write(s) had no usable created_at "
            "timestamp and were excluded from write-time comparisons."
        )
    if lost_count is not None and lost_count > 0:
        caveats.append(
            f"{lost_count} acknowledged write(s) were not found on the promoted "
            "Singapore database; these are lost acknowledged writes (RPO records)."
        )
    if len(failed) > 0:
        caveats.append(
            f"{len(failed)} request(s) failed or were rejected with a status other "
            "than 201; these writes were never accepted by the primary and are "
            "excluded from acknowledged-write loss and RPO records."
        )
    if never_accepted_total != len(failed):
        caveats.append(
            f"{never_accepted_total - len(failed)} request(s) returned HTTP 201 "
            "without a note_id and were treated as not acknowledged."
        )
    if mode == ABRUPT_MODE and mumbai_state.get("db_status") != "stopped":
        caveats.append(
            f"The Mumbai primary database was still {mumbai_state.get('db_status') or 'unknown'} "
            "at final-state collection; do not restart the Mumbai application or route writes "
            "there. Keep the evidence and destroy the disposable lab stack with terraform destroy "
            "before redeploying."
        )
    for check in checks:
        if check["status"] != "pass":
            caveats.append(
                f"Missing or incomplete evidence ({check['name']}): {check['detail']}"
            )

    report = {
        "drill_date": drill_started_event.get("date") or evidence_dir.name,
        "generated_at_utc": utc_now(),
        "mode": mode,
        "test_conditions": test_conditions,
        "metrics": metrics,
        "evidence_completeness": {
            "complete": complete,
            "checks": checks,
            "missing": missing_checks,
        },
        "timeline_utc": timeline_utc,
        "caveats": caveats,
    }
    if mode == ABRUPT_MODE:
        report["timestamps"] = timestamps
    return report, complete


def write_report(path, report):
    temp = path.parent / f".report.json.tmp.{os.getpid()}"
    temp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(temp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--evidence-dir",
        required=True,
        help="Drill evidence directory produced by run_drill.sh or run_abrupt_drill.sh",
    )
    args = parser.parse_args()
    evidence_dir = Path(args.evidence_dir)
    try:
        report, complete = build_report(evidence_dir)
    except EvidenceError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    output = evidence_dir / "report.json"
    try:
        write_report(output, report)
    except OSError as exc:
        print(f"ERROR: Could not write {output}: {exc}", file=sys.stderr)
        return 1

    metrics = report["metrics"]
    print(f"Report written: {output}")
    print(f"Mode: {report['mode']}")
    print(
        f"RTO={metrics['rto_seconds']}s, "
        f"RPO records lost={metrics['rpo_records_lost']}, "
        f"RPO seconds={metrics['rpo_seconds']}, "
        f"promotion={metrics['promotion_duration_seconds']}s, "
        f"failed requests={metrics['failed_requests_total']}, "
        f"replicated acknowledged writes="
        f"{metrics['acknowledged_writes_replicated']}/{metrics['acknowledged_writes']}"
    )
    print(f"Evidence complete: {'yes' if complete else 'no'}")
    for caveat in report["caveats"]:
        print(f"Caveat: {caveat}")
    return 0 if complete else 3


if __name__ == "__main__":
    sys.exit(main())
