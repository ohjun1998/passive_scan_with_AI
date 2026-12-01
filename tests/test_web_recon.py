"""Exercise offline attachments and local-only enrichment of completed Actions reports."""
from contextlib import contextmanager
from http.client import HTTPConnection
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote
from zipfile import ZipFile

from host_inventory import render
from local_web import ReportServer
from recon_upload import archive_html, receive_files
from report_dashboard import read_dashboard


def inputs(folder):
    host = "shop.example.test"
    for collector in ("gau", "waybackurls"):
        (folder / f"{collector}.json").write_text(json.dumps({"host": host, "urls": [f"https://{host}/catalog"]}))
    report = folder / "passive_recon_report_20261201_2100.html"
    render(host, folder, report)
    api = {"openapi": "3.0.3", "info": {"title": "Sample", "version": "1"},
           "servers": [{"url": f"https://{host}"}],
           "paths": {"/catalog": {"get": {"tags": ["Catalog"], "summary": "List catalog", "responses": {}}}}}
    return report, json.dumps(api).encode("utf-8")


@contextmanager
def launcher(folder):
    with ReportServer(0, folder) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(2)


def call(server, method, endpoint, body=b"", options=None):
    headers = {"Origin": server.origin, "X-Local-Session": server.token}
    if options is not None:
        headers["X-Run-Options"] = quote(json.dumps(options))
    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        conn.request(method, endpoint, body, headers)
        reply = conn.getresponse()
        return reply.status, reply.read()
    finally:
        conn.close()


def upload(server, items, **options):
    files = [{"role": role, "name": name, "size": len(data)} for role, name, data in items]
    status, response = call(server, "POST", "/api/recon", b"".join(item[2] for item in items),
                            {**options, "files": files})
    if status != 202:
        raise AssertionError((status, response))
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        _, response = call(server, "GET", "/api/state")
        state = json.loads(response)
        if state["job"].get("phase") not in {"running", "upload"}:
            return state
        time.sleep(.02)
    raise AssertionError("정찰 자료 처리 대기 시간 초과")


class WebReconTests(unittest.TestCase):
    def test_failed_collector_run_can_publish_a_reviewable_report(self):
        with TemporaryDirectory() as tmp, launcher(Path(tmp)) as server:
            with patch("actions_run.credential", return_value="fixture"), patch("actions_run.dispatch", return_value=123), \
                    patch("actions_run.status", return_value=("completed", "failure")), patch("actions_run.api") as api:
                api.return_value = {"artifacts":[{"name":"passive-domain-report-secured","expired":False}]}
                server.follow_actions("shop.example.test")
                self.assertEqual(server.job["phase"], "done")
                self.assertTrue(server.job["remote_ready"])
                api.return_value = {"artifacts":[]}
                server.follow_actions("shop.example.test")
                self.assertEqual(server.job["phase"], "error")

    def test_import_and_remote_completion_keep_evidence_local(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            report, api = inputs(folder)
            with launcher(folder / "out") as server:
                evidence = ("evidence", "api.json", api)
                first = upload(server, [("current", "current.html", report.read_bytes()), evidence])
                self.assertEqual(first["job"]["phase"], "done", first["job"])
                _, html = call(server, "GET", first["job"]["url"])
                self.assertIn(b"Catalog", html)
                self.assertEqual(len(first["history"]), 1)
                old = next((folder / "out").glob("recon-*/dashboard.html")).read_bytes()

                def download(run_id, token, temp):
                    archive = temp / "passive_recon_report_secured.zip"
                    with ZipFile(archive, "w") as bundle:
                        bundle.write(report, report.name)
                    return archive

                with patch("actions_run.credential", return_value="fake-token"), patch(
                        "actions_run.dispatch", return_value=321) as dispatch, patch(
                        "actions_run.status", return_value=("completed", "success")), patch(
                        "actions_run.download_report", side_effect=download) as fetch:
                    result = upload(server, [("previous", "previous.html", old), evidence], domain="shop.example.test")
                dispatch.assert_called_once_with("shop.example.test", "fake-token")
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(result["job"]["phase"], "done", result["job"])
                self.assertEqual(result["job"]["url"], result["history"][0]["url"])
                self.assertEqual(len(result["history"]), 2)
                self.assertTrue(result["job"]["remote_ready"])
                self.assertTrue(all(not list(run.glob("*.json")) for run in (folder / "out").iterdir()))
                for output in (folder / "out").glob("recon-*/dashboard.html"):
                    current = read_dashboard(output)[0]
                    self.assertIn("archiveRecon", current)
                    self.assertIn("Catalog", json.dumps(current["archiveRecon"]))

    def test_reject_path_overlap_and_partial_payload(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            entry = {"role": "current", "name": "a.html", "size": 5}
            for entries, size in [([{**entry, "name": "../a.html"}], 5), ([entry, entry], 10),
                                  ([entry], 6), ([entry], 0), ([{**entry, "size": False}], 0)]:
                with self.subTest(entries=entries), self.assertRaises(ValueError):
                    receive_files(BytesIO(b""), entries, size, folder, False)
            with self.assertRaisesRegex(ValueError, "중단"):
                receive_files(BytesIO(b"xx"), [entry], 5, folder, False)

    def test_wrapper_extracts_only_expected_report(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            inner = BytesIO()
            with ZipFile(inner, "w") as archive:
                archive.writestr("passive_recon_report_20261201_2000.html", b"original")
                archive.writestr("../other.txt", b"ignored")
            bundle = folder / "download.zip"
            with ZipFile(bundle, "w") as archive:
                archive.writestr("passive_recon_report_secured.zip", inner.getvalue())
            self.assertEqual(archive_html(bundle, folder, "").read_bytes(), b"original")
            self.assertEqual({p.name for p in folder.iterdir()}, {"download.zip", "archive-inner.zip", "archive-report.html"})
