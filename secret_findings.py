"""Scan saved scripts offline and export only finding metadata."""
import argparse
from contextlib import closing
from functools import lru_cache
import hmac
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile


def configured_qa_token(environ):
    mode = environ.get("EXTERNAL_VERIFICATION", "false").lower()
    if mode == "false":
        return ""
    if mode != "true":
        raise ValueError("EXTERNAL_VERIFICATION에는 true 또는 false를 지정하세요.")
    token = environ.get("QA_VERIFICATION_TOKEN", "")
    if not re.fullmatch(r"(?:ghp_|github_pat_)[a-zA-Z0-9_]+", token):
        raise ValueError("외부 검증 ON에는 테스트 계정의 GitHub PAT를 QA_VERIFICATION_TOKEN에 등록하세요.")
    return token


def verify_qa_token(configured_token):
    # The endpoint, request path and credential all come from trusted configuration.
    # http.client does not follow redirects or consult proxy environment variables.
    try:
        with closing(HTTPSConnection("api.github.com", timeout=5)) as conn:
            conn.request("GET", "/user", headers={
                "Authorization": "Bearer " + configured_token,
                "User-Agent": "passive-scan-qa",
            })
            with conn.getresponse() as response:
                if response.status == 200:
                    return "검증됨 (등록한 QA 토큰)"
                if response.status == 401:
                    return "인증 거부 (등록한 QA 토큰)"
    except (OSError, HTTPException):
        pass
    return "판정 보류 (등록한 QA 토큰)"


def summarize(lines, output, configured_token, verify):
    for line in lines:
        finding = json.loads(line)
        source = finding["SourceMetadata"]["Data"]["Filesystem"]["file"]
        detector = finding["DetectorName"]
        filename = Path(source).name
        if not filename or not detector or any(c in filename + detector for c in "\n\r\t"):
            raise ValueError("검사 결과의 파일명 또는 탐지기 이름을 읽을 수 없습니다.")
        state = "미검증"
        if configured_token and detector.casefold() == "github":
            raw = finding.get("Raw")
            if isinstance(raw, str) and hmac.compare_digest(raw.encode(), configured_token.encode()):
                state = verify(configured_token)
        output.write(f"{filename}\t{detector}\t{state}\n")


def offline_command(directory):
    binary = shutil.which("trufflehog")
    if binary is None:
        raise ValueError("TruffleHog 실행 파일이 필요합니다.")
    # Keep the scanner isolated even if a detector ignores its verification flag.
    # Drop privilege again before inspecting files from the target site.
    cmd = ["unshare", "--net", "--", "setpriv", f"--reuid={os.getuid()}",
           f"--regid={os.getgid()}", "--clear-groups", "--no-new-privs",
           binary, "--no-verification", "--no-update", "--json", "filesystem", str(directory)]
    return ["sudo", "-n", *cmd] if os.geteuid() else cmd


def scan_directory(directory, output_path, configured_token, verify):
    # Only filenames, detector types and statuses can reach the results directory.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL") if key in os.environ}
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output_path.parent,
                            delete=False) as staged:
        try:
            with subprocess.Popen(offline_command(directory), stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, encoding="utf-8", env=env) as scanner:
                try:
                    with scanner.stdout as lines:
                        summarize(lines, staged, configured_token, verify)
                except BaseException:
                    scanner.kill()
                    raise
                if scanner.wait():
                    raise ValueError("오프라인 TruffleHog 실행에 실패했습니다. 네트워크 격리와 설치 상태를 확인하세요.")
            staged.flush()
            os.replace(staged.name, output_path)
        finally:
            Path(staged.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", type=int, choices=range(20))
    args = parser.parse_args()
    group = f"{args.group:02d}"
    suffix = "_js_files_" + group
    results = Path("results")
    results.mkdir(exist_ok=True)
    try:
        token = configured_qa_token(os.environ)
        verify = lru_cache(maxsize=1)(verify_qa_token)
        for directory in sorted(results.glob("*" + suffix)):
            if directory.is_dir():
                name = directory.name[:-len(suffix)]
                scan_directory(directory, results / f"{name}_trufflehog_{group}.txt", token, verify)
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
