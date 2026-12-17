#!/usr/bin/env python3
"""Continuously POST notes to the Mumbai primary and log every result.

Usage:
    python continuous_writes.py <base_url> <log_path> [duration_seconds] [stop_file]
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

def main():
    base = sys.argv[1].rstrip("/")
    log_path = sys.argv[2]
    duration = int(sys.argv[3]) if len(sys.argv) > 3 else 1800
    stop_file = sys.argv[4] if len(sys.argv) > 4 else None
    end = time.time() + duration
    seq = 0

    with open(log_path, "a", encoding="utf-8") as log:
        log.write("# started_at=%s base=%s duration=%ss\n" % (utc_now(), base, duration))
        log.flush()
        while time.time() < end:
            if stop_file and os.path.exists(stop_file):
                log.write("# stop_file_seen=%s\n" % utc_now())
                log.flush()
                break
            seq += 1
            sent = utc_now()
            content = "continuous-%s-%04d" % (sent, seq)
            data = json.dumps({"content": content}).encode("utf-8")
            req = Request(
                base + "/api/notes",
                data=data,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            status = None
            note_id = ""
            created = ""
            detail = ""
            try:
                with urlopen(req, timeout=15) as response:
                    status = response.status
                    body = response.read().decode("utf-8")
                    parsed = json.loads(body) if body else {}
                    note_id = parsed.get("id", "")
                    created = parsed.get("created_at", "")
            except HTTPError as exc:
                status = exc.code
                detail = exc.read().decode("utf-8", errors="replace")[:200]
            except URLError as exc:
                status = "URLError"
                detail = str(exc)[:200]
            log.write("%s,%s,%s,%s,%s\n" % (sent, status, note_id, created, detail))
            log.flush()
            time.sleep(2)
        log.write("# stopped_at=%s seq=%d\n" % (utc_now(), seq))
        log.flush()

if __name__ == "__main__":
    main()
