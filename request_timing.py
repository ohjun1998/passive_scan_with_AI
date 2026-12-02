"""Measure client-side HTTP attempts for the load report without retaining request data."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from uuid import uuid4


@dataclass
class RequestTiming:
    status: int | None = None


_write_lock = Lock()
_warned_files = set()


@contextmanager
def measure_request(tool, host):
    """Wrap dispatch through response read/close; the caller supplies only a hostname."""
    timing = RequestTiming()
    path = os.environ.get("REQUEST_LOAD_FILE")
    if not path:
        yield timing
        return
    started_ns = time.time_ns()
    clock = time.monotonic_ns()
    outcome = "response"
    try:
        yield timing
    except HTTPError as error:
        # urllib reports completed HTTP error responses and unfollowed redirects here.
        timing.status = error.code
        raise
    except BaseException as error:
        reason = error.reason if isinstance(error, URLError) else error
        outcome = "timeout" if isinstance(reason, TimeoutError) else "failed"
        raise
    finally:
        elapsed_ns = time.monotonic_ns() - clock
        event = {
            "id": uuid4().hex, "tool": tool, "host": host,
            "startUs": started_ns // 1000, "endUs": (started_ns + elapsed_ns) // 1000,
            "status": timing.status if type(timing.status) is int else None,
            "outcome": outcome,
        }
        line = json.dumps(event, separators=(",", ":")) + "\n"
        with _write_lock:
            try:
                with open(path, "a", encoding="utf-8") as stream:
                    stream.write(line)
            except OSError as error:
                if path not in _warned_files:
                    print(f"요청 시간 기록 일부 누락 ({type(error).__name__})", file=sys.stderr)
                    _warned_files.add(path)
                    try:
                        Path(path + ".partial").touch()
                    except OSError:
                        pass  # A missing or unwritable telemetry directory cannot hold the marker either.
