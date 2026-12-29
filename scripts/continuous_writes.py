#!/usr/bin/env python3
"""Continuously POST notes to the Mumbai primary and log every result as JSON Lines.

Usage:
    python continuous_writes.py <base_url> <log_path.jsonl> [duration_seconds] [stop_file]

Every request gets one JSON line in the log, including failed requests and
exceptions. The writer stops when the duration expires, the optional stop file
appears, or it receives SIGINT/SIGTERM, and always writes an end event.
"""
import json
import os
import signal
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

REQUEST_INTERVAL_SECONDS = 2.0
REQUEST_TIMEOUT_SECONDS = 15


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clean_detail(value):
    text = " ".join(str(value).split())
    return text[:300] if text else None


def write_event(log, record):
    log.write(json.dumps(record, ensure_ascii=True) + "\n")
    log.flush()


def wait_for_next_request(next_request_at, deadline, stop_file, stop_state):
    while time.monotonic() < next_request_at:
        if stop_state["signal"]:
            return False
        if stop_file and os.path.exists(stop_file):
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(max(0.0, min(0.1, next_request_at - time.monotonic(), remaining)))
    return True


def send_note(base, content):
    payload = json.dumps({"content": content}).encode("utf-8")
    req = Request(
        base + "/api/notes",
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    status = None
    note_id = None
    created = None
    detail = None
    error_type = None
    body = ""
    try:
        with urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            status = response.status
            body = response.read().decode("utf-8", errors="replace")
        parsed = {}
        if body:
            try:
                parsed = json.loads(body)
            except ValueError as exc:
                error_type = type(exc).__name__
                detail = clean_detail(f"Invalid JSON response: {exc}; body={body}")
        if isinstance(parsed, dict):
            note_id = parsed.get("id")
            created = parsed.get("created_at")
        elif error_type is None:
            error_type = "ResponseError"
            detail = clean_detail(f"Unexpected response body: {body}")
        if status == 201 and note_id is None and error_type is None:
            error_type = "MissingNoteId"
            detail = clean_detail(f"HTTP 201 response missing note id: {body}")
    except HTTPError as exc:
        status = exc.code
        detail = clean_detail(exc.read().decode("utf-8", errors="replace"))
    except URLError as exc:
        status = "URLError"
        error_type = type(exc).__name__
        detail = clean_detail(exc)
    except Exception as exc:
        status = type(exc).__name__
        error_type = type(exc).__name__
        detail = clean_detail(f"{type(exc).__name__}: {exc}")
        print(f"WARNING: request failed with {type(exc).__name__}: {exc}", file=sys.stderr)

    acknowledged = status == 201 and note_id is not None
    record = {
        "event": "request",
        "status": status,
        "note_id": note_id,
        "created_at": created,
        "detail": detail,
    }
    if error_type:
        record["error_type"] = error_type
    return record, acknowledged


def main():
    if len(sys.argv) < 3:
        raise SystemExit(
            "Usage: python continuous_writes.py <base_url> <log_path.jsonl> "
            "[duration_seconds] [stop_file]"
        )
    base = sys.argv[1].rstrip("/")
    log_path = sys.argv[2]
    duration = int(sys.argv[3]) if len(sys.argv) > 3 else 1800
    stop_file = sys.argv[4] if len(sys.argv) > 4 else None

    stop_state = {"signal": None, "at_utc": None}

    def handle_signal(signum, frame):
        stop_state["signal"] = signal.Signals(signum).name
        stop_state["at_utc"] = utc_now()

    previous_handlers = {
        sig: signal.signal(sig, handle_signal) for sig in (signal.SIGINT, signal.SIGTERM)
    }

    started_mono = time.monotonic()
    deadline = started_mono + duration
    next_request_at = started_mono
    seq = 0
    acknowledged = 0
    rejected = 0
    last_success_sequence = 0
    end_reason = "duration_expired"
    end_error = None

    try:
        with open(log_path, "a", encoding="utf-8", newline="\n") as log:
            write_event(log, {
                "event": "start",
                "started_at_utc": utc_now(),
                "base_url": base,
                "duration_seconds": duration,
                "stop_file": stop_file,
            })
            try:
                while True:
                    if stop_state["signal"]:
                        end_reason = "signal"
                        write_event(log, {
                            "event": "signal_received",
                            "signal": stop_state["signal"],
                            "at_utc": stop_state["at_utc"],
                        })
                        break
                    if stop_file and os.path.exists(stop_file):
                        end_reason = "stop_file"
                        write_event(log, {"event": "stop_file_seen", "at_utc": utc_now()})
                        break
                    now = time.monotonic()
                    if now >= deadline:
                        end_reason = "duration_expired"
                        break
                    if now < next_request_at:
                        wait_for_next_request(next_request_at, deadline, stop_file, stop_state)
                        continue

                    next_seq = seq + 1
                    sent_at = utc_now()
                    content = "continuous-%s-%04d" % (sent_at, next_seq)
                    record, is_acknowledged = send_note(base, content)
                    seq = next_seq
                    completed_at = utc_now()
                    if is_acknowledged:
                        acknowledged += 1
                        last_success_sequence = seq
                    else:
                        rejected += 1
                    record.update({
                        "seq": seq,
                        "sent_at_utc": sent_at,
                        "completed_at_utc": completed_at,
                        "outcome": "acknowledged" if is_acknowledged else "rejected",
                        "last_success_sequence": last_success_sequence,
                    })
                    write_event(log, record)
                    next_request_at = time.monotonic() + REQUEST_INTERVAL_SECONDS
            except BaseException as exc:
                end_reason = "error"
                end_error = {
                    "type": type(exc).__name__,
                    "detail": clean_detail(f"{type(exc).__name__}: {exc}"),
                }
                print(
                    f"ERROR: continuous writer stopped on {end_error['type']}: {exc}",
                    file=sys.stderr,
                )
                raise
            finally:
                ended_at = utc_now()
                end_record = {
                    "event": "end",
                    "ended_at_utc": ended_at,
                    "completed_at_utc": ended_at,
                    "reason": end_reason,
                    "requests": seq,
                    "last_sequence": seq,
                    "acknowledged": acknowledged,
                    "rejected": rejected,
                    "last_success_sequence": last_success_sequence,
                }
                if end_error:
                    end_record["error"] = end_error
                write_event(log, end_record)
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    main()
