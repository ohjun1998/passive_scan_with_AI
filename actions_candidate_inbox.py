"""M5에서 완료된 GitHub Actions 보고서의 검토 후보를 ChatGPT로 정리합니다."""

import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time

from candidate_review import NoCandidateGroups, review_candidates
from candidate_review_archive import ArchiveError, extract_report
from chatgpt_qa import SubscriptionError


REPO = "github.com/ohjun1998/passive_scan_with_AI"
BRANCH = "maim"
WORKFLOW = "passive_recon.yml"
ARTIFACT = "passive-recon-master-report-secured"
ZIP_NAME = "passive_recon_report_secured.zip"
POLL_SECONDS = 60


class InboxError(ValueError):
    """An operation cannot be completed safely."""


def gh(*args, timeout=45):
    env = {**os.environ, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1", "GH_PAGER": "cat"}
    try:
        result = subprocess.run(["gh", *args], env=env, check=True, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        raise InboxError("GitHub 조회 또는 다운로드에 실패했습니다. gh auth status와 연결 상태를 확인하세요.") from error
    return result.stdout


def recent_runs():
    output = gh("run", "list", "--repo", REPO, "--workflow", WORKFLOW, "--branch", BRANCH,
                "--event", "workflow_dispatch", "--limit", "50",
                "--json", "databaseId,number,status,conclusion")
    try:
        runs = json.loads(output)
        if not isinstance(runs, list) or any(
            not isinstance(run, dict)
            or any(type(run.get(key)) is not int or run[key] <= 0 for key in ("databaseId", "number"))
            or any(not isinstance(run.get(key), str) for key in ("status", "conclusion"))
            for run in runs
        ):
            raise ValueError
        return runs
    except ValueError as error:
        raise InboxError("GitHub 실행 목록의 형식을 확인할 수 없습니다.") from error


def has_artifact(run_id):
    output = gh("api", "--hostname", "github.com", "--paginate",
                f"repos/{REPO.split('/', 1)[1]}/actions/runs/{run_id}/artifacts?per_page=100",
                "--jq", f'.artifacts[] | select(.name == "{ARTIFACT}" and .expired == false) | .id')
    if not output.strip():
        return False
    if len(output.split()) != 1:
        raise InboxError("같은 이름의 통합 산출물이 여러 개입니다.")
    return True


def download_report(run_id, directory, password):
    gh("run", "download", str(run_id), "--repo", REPO, "--name", ARTIFACT,
       "--dir", str(directory), timeout=1800)
    return extract_report(directory / ZIP_NAME, directory, password)


def read_password(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        metadata = os.fstat(source.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600
                or metadata.st_uid != os.getuid()):
            raise InboxError("보고서 암호 파일은 본인 소유이며 권한이 600인 일반 파일이어야 합니다.")
        line = source.read(4097)
    password = line.removesuffix(b"\n").removesuffix(b"\r")
    if not password or len(line) > 4096 or any(char in password for char in (b"\n", b"\r", b"\0")):
        raise InboxError("보고서 암호 파일에는 암호 한 줄만 입력하세요.")
    return password


def save_state(path, state):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump(state, file)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def poll(directory, password):
    runs = recent_runs()
    state_path = directory / "state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if (not isinstance(state, dict) or type(state.get("baseline")) is not int
                or state["baseline"] < 0 or not isinstance(state.get("handled"), dict)):
            raise ValueError
    except FileNotFoundError:
        state = {"baseline": max((run["number"] for run in runs), default=0), "handled": {}}
        save_state(state_path, state)
        print(f"감시 기준을 저장했습니다. 이후 시작된 실행만 처리합니다 (현재 #{state['baseline']}).", flush=True)
        return 0
    except ValueError as error:
        raise InboxError("감시 상태 파일의 형식이 올바르지 않습니다.") from error

    errors = False
    for run in sorted(runs, key=lambda item: item["number"]):
        run_id = run["databaseId"]
        key = str(run_id)
        if (run["number"] <= state["baseline"] or key in state["handled"]
                or (run["status"], run["conclusion"]) != ("completed", "success")):
            continue
        result_directory = directory / key
        try:
            if not has_artifact(run_id):
                state["handled"][key] = "no_artifact"
            else:
                print(f"실행 #{run['number']} ({key}): 통합 보고서를 다운로드합니다.", flush=True)
                # Both directories are on the same filesystem, so publishing the HTML is atomic.
                with TemporaryDirectory(prefix="download-", dir=directory) as temp:
                    report = download_report(run_id, Path(temp), password)
                    # Persist before the model call so a restart cannot consume quota twice.
                    state["handled"][key] = "started"
                    save_state(state_path, state)
                    output = review_candidates(report)
                    output.chmod(0o600)
                    result_directory.mkdir(mode=0o700, exist_ok=True)
                    output.replace(result_directory / output.name)
                state["handled"][key] = "saved"
                print(f"실행 #{run['number']}: {result_directory / output.name}", flush=True)
        except NoCandidateGroups:
            state["handled"][key] = "no_candidates"
            print(f"실행 #{run['number']}: 정리할 규칙 일치 묶음이 없습니다.", flush=True)
        except (ArchiveError, SubscriptionError) as error:
            state["handled"][key] = "failed"
            print(f"실행 #{run['number']}: {error}", file=sys.stderr, flush=True)
            errors = True
        except InboxError as error:
            # A transient GitHub failure before any model call can be retried next poll.
            print(f"실행 #{run['number']}: {error}", file=sys.stderr, flush=True)
            errors = True
        except (OSError, ValueError, KeyError, TypeError):
            state["handled"][key] = "failed"
            print(f"실행 #{run['number']}: 보고서를 읽거나 결과를 저장할 수 없습니다.",
                  file=sys.stderr, flush=True)
            errors = True
        save_state(state_path, state)
    return int(errors)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--watch", action="store_true", help="1분마다 새로 완료된 실행 확인")
    mode.add_argument("--once", action="store_true", help="새로 완료된 실행 한 번 확인")
    parser.add_argument("--password-file", type=Path,
                        default=Path.home() / ".config/passive-scan/report-password",
                        help="보고서 ZIP 암호 파일 (기본: ~/.config/passive-scan/report-password)")
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        parser.error("이 감시기는 M5 Ubuntu의 Linux 환경에서 실행하세요.")

    import fcntl

    directory = Path.home() / "PassiveScanReports/actions-review"
    try:
        password = read_password(args.password_file.expanduser())
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        metadata = directory.lstat()
        if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077):
            raise InboxError("결과 폴더는 본인 소유이며 다른 사용자 권한이 없는 폴더여야 합니다.")
        with (directory / "watch.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise InboxError("이미 보고서 감시기가 실행 중입니다.") from error
            while True:
                try:
                    code = poll(directory, password)
                except InboxError as error:
                    print(error, file=sys.stderr, flush=True)
                    code = 1
                if args.once:
                    return code
                time.sleep(POLL_SECONDS)
    except InboxError as error:
        parser.exit(1, f"{error}\n")
    except OSError:
        parser.exit(1, "암호 파일을 읽거나 결과 폴더에 접근할 수 없습니다. 파일 위치와 권한을 확인하세요.\n")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
