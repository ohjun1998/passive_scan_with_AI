"""Retry transient Go dependency download failures without weakening verification."""
import os
import re
import subprocess
import sys
import time


RETRY_DELAYS = (5, 15)
TRANSIENT_ERRORS = re.compile(
    r"stream error:|http2:|HTTP/2.*INTERNAL_ERROR|connection reset by peer|"
    r"connection refused|i/o timeout|TLS handshake timeout|context deadline exceeded|"
    r"temporary failure in name resolution|no such host|unexpected EOF|:\s*EOF\b|"
    r"(?:status(?: code)?[: ]+|\b)(?:429 Too Many Requests|500 Internal Server Error|"
    r"502 Bad Gateway|503 Service Unavailable|504 Gateway Timeout)",
    re.IGNORECASE,
)
PERMANENT_ERRORS = re.compile(
    r"checksum mismatch|SECURITY ERROR|unknown revision|"
    r"updates to go\.mod needed|syntax error:|undefined:|cannot use .+ as .+ value",
    re.IGNORECASE,
)


def run_go(args, *, cwd=None, env=None, capture_stdout=False):
    """Run Go with at most three attempts, returning stdout when requested."""
    command = ["go", *args]
    environment = dict(os.environ if env is None else env)
    for attempt in range(len(RETRY_DELAYS) + 1):
        result = subprocess.run(command, cwd=cwd, env=environment.copy(),
                                capture_output=True, text=True)
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr, flush=True)
        if not capture_stdout and result.stdout:
            print(result.stdout, end="", flush=True)
        if result.returncode == 0:
            return result.stdout if capture_stdout else ""

        diagnostic = result.stdout + "\n" + result.stderr
        # go mod download -json reports some failures inside JSON on stdout.
        if capture_stdout and result.stdout:
            print(result.stdout, end="", file=sys.stderr, flush=True)
        if (attempt == len(RETRY_DELAYS) or PERMANENT_ERRORS.search(diagnostic)
                or not TRANSIENT_ERRORS.search(diagnostic)):
            raise subprocess.CalledProcessError(result.returncode, command,
                                                output=result.stdout, stderr=result.stderr)

        if re.search(r"stream error:|http2:|HTTP/2", diagnostic, re.IGNORECASE):
            debug = [setting for setting in environment.get("GODEBUG", "").split(",")
                     if setting and not setting.startswith("http2client=")]
            environment["GODEBUG"] = ",".join([*debug, "http2client=0"])
            print("Retrying Go downloads with HTTP/2 disabled for this command.",
                  file=sys.stderr, flush=True)
        delay = RETRY_DELAYS[attempt]
        print(f"Transient Go download failure. Retrying in {delay}s "
              f"(attempt {attempt + 2}/{len(RETRY_DELAYS) + 1}).",
              file=sys.stderr, flush=True)
        time.sleep(delay)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python3 telemetry/go_retry.py <go arguments>")
    try:
        run_go(sys.argv[1:])
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode)
