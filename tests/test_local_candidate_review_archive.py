import os
from pathlib import Path
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import warnings
from zipfile import ZipFile, ZipInfo

from candidate_review_archive import ArchiveError, extract_report


REPORT = "passive_recon_report_20261205_1030.html"
HTML = b"<html>Saved report fixture</html>"
PASSWORD = b"fixture-password"


class CandidateReviewArchiveTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.dest = self.root / "staging"
        self.dest.mkdir()
        self.archive = self.root / "report.zip"

    def test_rejects_ambiguous_or_nested_report_entries(self):
        for names in [(REPORT, REPORT), ("../" + REPORT,), ("screenshots/" + REPORT,)]:
            with self.subTest(names=names):
                with ZipFile(self.archive, "w") as bundle, warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    for name in names:
                        bundle.writestr(name, HTML)
                with self.assertRaisesRegex(ArchiveError, "정확히 하나"):
                    extract_report(self.archive, self.dest, PASSWORD)
                self.assertFalse(list(self.dest.iterdir()))
                self.assertFalse((self.root / REPORT).exists())

    def test_rejects_link_and_plaintext(self):
        link = ZipInfo(REPORT)
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for info, message in [(link, "일반 파일"), (REPORT, "암호화")]:
            with self.subTest(info=info):
                with ZipFile(self.archive, "w") as bundle:
                    bundle.writestr(info, HTML)
                with self.assertRaisesRegex(ArchiveError, message):
                    extract_report(self.archive, self.dest, PASSWORD)
                self.assertFalse(list(self.dest.iterdir()))

    @unittest.skipUnless(shutil.which("zip"), "Info-ZIP is needed to create an encrypted fixture")
    def test_only_extracts_the_encrypted_html(self):
        (self.root / REPORT).write_bytes(HTML)
        (self.root / "screenshot.jpeg").write_bytes(b"fake image")
        subprocess.run(["zip", "-q", "-P", PASSWORD.decode("ascii"), str(self.archive), REPORT, "screenshot.jpeg"],
                       cwd=self.root, check=True, capture_output=True, timeout=15)

        with patch("candidate_review_archive.MAX_REPORT_BYTES", len(HTML) - 1):
            with self.assertRaisesRegex(ArchiveError, "크기"):
                extract_report(self.archive, self.dest, PASSWORD)
        with self.assertRaisesRegex(ArchiveError, "암호가 맞지 않습니다"):
            extract_report(self.archive, self.dest, b"incorrect-fixture-password")
        self.assertFalse(list(self.dest.iterdir()))

        result = extract_report(self.archive, self.dest, PASSWORD)
        self.assertEqual(result.read_bytes(), HTML)
        self.assertEqual(list(self.dest.iterdir()), [result])
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(result.stat().st_mode), 0o600)
        result.write_bytes(b"do not overwrite")
        with self.assertRaises(FileExistsError):
            extract_report(self.archive, self.dest, PASSWORD)
        self.assertEqual(result.read_bytes(), b"do not overwrite")


if __name__ == "__main__":
    unittest.main()
