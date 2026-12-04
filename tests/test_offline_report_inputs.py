import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from indexed_pages import collect
from report_dashboard import read_dashboard
from txt_to_excel import build_advanced_excel_report


class OfflineReportInputsTests(unittest.TestCase):
    def test_twenty_shards_with_120_registered_targets(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            results = work / "results"
            results.mkdir()
            targets = [f"h{i:03}.example" for i in range(120)]
            (work / "targets.txt").write_text("\n".join(targets))
            indexed_urls = set()
            queries = []

            def public_search(query):
                queries.append(query)
                host = query.removeprefix("site:")
                url = f"https://{host}/public"
                indexed_urls.add(url)
                return [{"href": url}, {"href": "https://outside.invalid/"}]

            for group in range(20):
                assigned = targets[group::20]
                shard = collect(assigned, public_search)
                (results / f"indexed_pages_{group:02d}.json").write_text(json.dumps(shard))
                for host in assigned:
                    (results / f"{host}_waybackurls_{group:02d}.txt").write_text(f"https://{host}/page\n")

            self.assertEqual(Counter(queries), Counter("site:" + host for host in targets))
            for index, (state, detail, stamps) in enumerate([
                ("partial", "limit", ["20230101000000", "20190101000000"]),
                ("ok", "", []), ("failed", "timeout", []), ("failed", "missing_artifact", [])
            ]):
                host = targets[index]
                records = [{"url": f"https://{host}/page", "provider": "Wayback Machine",
                            "firstArchive": stamp} for stamp in stamps]
                data = {"source": "wayback-cdx", "host": host, "records": records,
                        "state": state, "detail": detail, "inputCount": len(stamps)}
                (results / f"{index}_wayback-cdx.json").write_text(json.dumps(data))

            with patch("socket.socket.connect", side_effect=AssertionError("unexpected HTTP connection")) as connect, \
                 patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")) as dns:
                report = build_advanced_excel_report(workspace=work, output_dir=work / "report", include_excel=False)
                connect.assert_not_called()
                dns.assert_not_called()

            run = read_dashboard(report)[0]
            self.assertEqual(len(run["assets"]), 120)
            dates = {host: stamp for host, _, stamp, *_ in run["assets"]}
            self.assertEqual([dates[h] for h in targets[:5]], [
                "2019-01-01", "기록 없음", "조회 실패", "날짜 미수집", "날짜 미수집"])
            search = next(sheet for sheet in run["extra"] if sheet["title"] == "공개 검색 색인")
            self.assertEqual({row[1] for row in search["rows"]}, indexed_urls)
