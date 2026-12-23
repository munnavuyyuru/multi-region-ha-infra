#!/usr/bin/env python3
"""Continuously POST notes to the Mumbai primary and log every result as JSON Lines.

Usage:
    python continuous_writes.py <base_url> <log_path.jsonl> [duration_seconds] [stop_file]

Each request produces exactly one JSON object on one line, including failed
requests, so the evidence log stays machine-readable even when the ALB returns
an HTML error page. Error bodies are whitespace-normalized and truncated.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clean_detail(value):
    text = " ".join(str(value).split())
    return text[:300] if text else None


def write_event(log, record):
    log.write(json.dumps(record, ensure_ascii=True) + "\n")
    log.flush()


def main():
    base = sys.argv[1].rstrip("/")
    log_path = sys.argv[2]
    duration = int(sys.argv[3]) if len(sys.argv) > 3 else 1800
    stop_file = sys.argv[4] if len(sys.argv) > 4 else None
    end = time.time() + duration
    seq = 0

    with open(log_path, "a", encoding="utf-8", newline="\n") as log:
        write_event(log, {
            "event": "start",
            "started_at_utc": utc_now(),
            "base_url": base,
            "duration_seconds": duration,
        })
        while time.time() < end:
            if stop_file and os.path.exists(stop_file):
                write_event(log, {"event": "stop_file_seen", "at_utc": utc_now()})
                break
            seq += 1
            sent = utc_now()
            content = "continuous-%s-%04d" % (sent, seq)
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
            try:
                with urlopen(req, timeout=15) as response:
                    status = response.status
                    body = response.read().decode("utf-8", errors="replace")
                    parsed = json.loads(body) if body else {}
                    note_id = parsed.get("id")
                    created = parsed.get("created_at")
            except HTTPError as exc:
                status = exc.code
                detail = clean_detail(exc.read().decode("utf-8", errors="replace"))
            except URLError as exc:
                status = "URLError"
                detail = clean_detail(exc)

            write_event(log, {
                "event": "request",
                "seq": seq,
                "sent_at_utc": sent,
                "status": status,
                "note_id": note_id,
                "created_at": created,
                "detail": detail,
            })
            time.sleep(2)
        write_event(log, {"event": "end", "ended_at_utc": utc_now(), "requests": seq})


if __name__ == "__main__":
    main()
