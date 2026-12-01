"""Local-only upload and archive handling for the domain report viewer."""
from pathlib import Path, PureWindowsPath
from zipfile import BadZipFile, ZipFile

from business_evidence import EXTENSIONS, MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES
from local_run import REPORT_NAME

REPORT_LIMIT = 128 * 1024**2
TOTAL_LIMIT = REPORT_LIMIT * 2 + MAX_TOTAL_BYTES


def receive_files(stream, entries, length, folder, remote):
    if not isinstance(entries, list) or len(entries) > MAX_FILES + 2:
        raise ValueError("입력 파일 목록을 확인하세요.")
    sizes = []
    seen = set()
    roles = {"current": [], "previous": [], "evidence": []}
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("입력 파일 형식이 올바르지 않습니다.")
        role, name, size = item.get("role"), item.get("name"), item.get("size")
        if role not in roles or not isinstance(name, str) or not 1 <= len(name) <= 180 or (
                any(ord(c) < 32 for c in name) or name in {".", ".."} or
                PureWindowsPath(name).name != name or ":" in name):
            raise ValueError("업로드 파일의 이름 또는 역할이 올바르지 않습니다.")
        if (role, name.casefold()) in seen:
            raise ValueError("같은 이름의 파일을 한 번씩만 선택하세요.")
        seen.add((role, name.casefold()))
        ext = Path(name).suffix.lower()
        allowed = {"current": {".html", ".zip"}, "previous": {".html"}, "evidence": EXTENSIONS}[role]
        if ext not in allowed or type(size) is not int or not 0 < size <= (MAX_FILE_BYTES if role == "evidence" else REPORT_LIMIT):
            raise ValueError("파일 형식 또는 크기를 확인하세요. 보고서는 128 MiB, 참고 자료는 파일당 8 MiB까지 받습니다.")
        path = folder / (str(len(sizes)) + ext)
        sizes.append((path, size))
        roles[role].append((name, path))
    if len(roles["current"]) != (0 if remote else 1) or len(roles["previous"]) > 1 or len(roles["evidence"]) > MAX_FILES:
        raise ValueError("현재 보고서와 이전 보고서의 선택을 확인하세요.")
    if sum(item["size"] for item in entries if item["role"] == "evidence") > MAX_TOTAL_BYTES:
        raise ValueError("참고 자료 전체 크기는 16 MiB 이내로 선택하세요.")
    if sum(size for _, size in sizes) != length or length > TOTAL_LIMIT:
        raise ValueError("전송한 파일 크기와 입력 목록이 일치하지 않거나 총 용량을 초과했습니다.")
    for path, size in sizes:
        with path.open("xb") as output:
            remaining = size
            while remaining:
                data = stream.read(min(256 * 1024, remaining))
                if not data:
                    raise ValueError("파일 전송이 중단되었습니다.")
                output.write(data)
                remaining -= len(data)
    return roles


def archive_html(path, directory, password, *, wrapped=True):
    if path.suffix.lower() == ".html":
        return path
    try:
        with ZipFile(path) as archive:
            reports = [i for i in archive.infolist() if REPORT_NAME.fullmatch(i.filename) and i.filename.lower().endswith(".html")]
            nested = False
            if len(reports) == 1:
                member = reports[0]
            else:
                wrappers = [i for i in archive.infolist() if i.filename == "passive_recon_report_secured.zip"]
                if reports or not wrapped or len(wrappers) != 1:
                    raise ValueError("ZIP에서 단일 도메인 HTML 보고서를 찾지 못했습니다.")
                member, nested = wrappers[0], True
            if not 0 < member.file_size <= REPORT_LIMIT:
                raise ValueError("보고서 압축 해제 후 크기가 허용 범위를 벗어났습니다.")
            if member.flag_bits & 1 and not password:
                raise ValueError("GitHub 보고서의 ZIP 암호를 입력하세요.")
            output = directory / ("archive-inner.zip" if nested else "archive-report.html")
            with archive.open(member, pwd=password.encode("utf-8") if password else None) as source, output.open("xb") as dest:
                remaining = member.file_size
                while remaining:
                    data = source.read(min(256 * 1024, remaining))
                    if not data:
                        raise ValueError("ZIP 보고서가 불완전합니다.")
                    dest.write(data)
                    remaining -= len(data)
    except BadZipFile:
        raise ValueError("ZIP 보고서 데이터가 손상되었습니다.") from None
    return archive_html(output, directory, password, wrapped=False) if nested else output
