"""Find the latest compatible encrypted checkpoint from this repository's successful workflow."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from domain_scope import allowed_host, scope_policy_fingerprint


WORKFLOW = ".github/workflows/passive_recon.yml"
MAX_CHECKPOINT = 32 * 1024 * 1024


def artifact_name(host, rules, password):
    host = allowed_host(host, rules)
    if not password:
        raise ValueError("보고서 암호가 필요합니다.")
    identity = "v1\n" + host + "\n" + scope_policy_fingerprint(host, rules)
    key = hmac.new(password.encode(), identity.encode(), hashlib.sha256).hexdigest()[:32]
    return "host-baseline-v1-" + key


def github_json(route):
    result = subprocess.run(["gh", "api", route], check=True, timeout=25, capture_output=True)
    return json.loads(result.stdout)


def latest_compatible(repo, name, current_run, get=github_json):
    # The name includes the authorized policy fingerprint. Verify the producing
    # run as well: an identically named PR/branch artifact is not a baseline.
    artifacts = get(f"repos/{repo}/actions/artifacts?name={name}&per_page=100")["artifacts"]
    candidates = sorted((a for a in artifacts if a["name"] == name and not a["expired"]
                         and 0 < a["size_in_bytes"] <= MAX_CHECKPOINT
                         and a.get("workflow_run", {}).get("head_branch") == "main"
                         and 0 < a["workflow_run"]["id"] < current_run),
                        key=lambda a: a["workflow_run"]["id"], reverse=True)
    for candidate in candidates:
        run_id = candidate["workflow_run"]["id"]
        run = get(f"repos/{repo}/actions/runs/{run_id}")
        if (run["id"] == run_id and run["event"] == "workflow_dispatch" and run["head_branch"] == "main"
                and run["path"] == WORKFLOW and run["status"] == "completed" and run["conclusion"] == "success"
                and run["repository"]["full_name"].casefold() == repo.casefold()
                and run["head_repository"]["full_name"].casefold() == repo.casefold()):
            return run_id
    return None


def restore(repo, name, current_run, password, destination):
    destination.unlink(missing_ok=True)
    try:
        run_id = latest_compatible(repo, name, current_run)
        if run_id is None:
            return "none"
        with TemporaryDirectory(dir=destination.parent) as folder:
            tmp = Path(folder)
            subprocess.run(["gh", "run", "download", str(run_id), "--repo", repo, "--name", name, "--dir", folder],
                           check=True, capture_output=True, timeout=50)
            encrypted = tmp / "checkpoint.gpg"
            if encrypted.is_symlink() or not encrypted.is_file() or encrypted.stat().st_size > MAX_CHECKPOINT:
                return "unavailable"
            verified = tmp / "snapshot.json"
            subprocess.run(["gpg", "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase-fd", "0",
                            "--max-output", str(MAX_CHECKPOINT), "--output", str(verified), "--decrypt", str(encrypted)],
                           check=True, input=(password + "\n").encode(), capture_output=True, timeout=30)
            if not isinstance(json.loads(verified.read_bytes()), dict):
                return "unavailable"
            verified.replace(destination)
        return "found"
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        # A failed or corrupt prior transfer must never be mistaken for an empty baseline.
        return "unavailable"


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    password = os.environ["REPORT_PASSWORD"]
    name = artifact_name(os.environ["SCAN_HOST"], os.environ["TARGET_DOMAINS"], password)
    state = restore(repo, name, int(os.environ["GITHUB_RUN_ID"]), password, Path("previous.json"))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"name={name}\nstate={state}\n")


if __name__ == "__main__":
    main()
