"""Read only the saved HTML from the secured GitHub Actions report bundle."""

import os
from pathlib import Path
import re
import shutil
import stat
from zipfile import BadZipFile, ZipFile
from zlib import error as DecompressionError


REPORT_NAME = re.compile(r"passive_recon_report_[0-9]{8}_[0-9]{4}\.html")
MAX_REPORT_BYTES = 256 * 1024 * 1024


class ArchiveError(ValueError):
    """The downloaded report archive could not be used."""


def extract_report(archive: Path, destination: Path, password: bytes) -> Path:
    """Extract the single expected, encrypted report into a private staging directory."""
    if not isinstance(password, bytes) or not password:
        raise ArchiveError("보고서 ZIP 암호가 비어 있습니다.")
    target = None
    complete = False
    try:
        with ZipFile(archive) as bundle:
            reports = [item for item in bundle.infolist() if REPORT_NAME.fullmatch(item.filename)]
            if len(reports) != 1:
                raise ArchiveError("ZIP 최상위에 HTML 보고서가 정확히 하나 있어야 합니다.")
            [report] = reports
            file_type = stat.S_IFMT(report.external_attr >> 16)
            if report.orig_filename != report.filename or file_type not in (0, stat.S_IFREG):
                raise ArchiveError("HTML 보고서가 일반 파일이 아닙니다.")
            if not report.flag_bits & 1:
                raise ArchiveError("HTML 보고서가 ZIP으로 암호화되어 있지 않습니다.")
            if not 0 < report.file_size <= min(MAX_REPORT_BYTES, shutil.disk_usage(destination).free):
                raise ArchiveError("HTML 보고서 크기가 허용 범위를 벗어나거나 디스크 공간이 부족합니다.")

            output = destination / report.filename
            with bundle.open(report, pwd=password) as source:
                fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                target = output
                with os.fdopen(fd, "wb") as sink:
                    shutil.copyfileobj(source, sink, length=1024 * 1024)
                    if sink.tell() != report.file_size:
                        raise ArchiveError("HTML 보고서의 ZIP 크기 정보가 일치하지 않습니다.")
        complete = True
        return output
    except (BadZipFile, RuntimeError, EOFError, DecompressionError):
        raise ArchiveError("보고서 ZIP이 손상되었거나 암호가 맞지 않습니다.") from None
    finally:
        if target is not None and not complete:
            target.unlink(missing_ok=True)
