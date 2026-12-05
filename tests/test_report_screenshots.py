"""Verify portable screenshot pixels and exact recorded destinations without network calls."""
import base64
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from local_run import import_report, run as local_report
from report_codec import DATA_TAG
from report_dashboard import read_dashboard, write_dashboard
from report_screenshots import embedded_assets, export_manifest, image_name, merge_manifests, screenshot_assets
from test_report_codec import example_run


PIXEL = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aLl8AAAAASUVORK5CYII=')


class ScreenshotReportTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.gallery = self.root / 'screenshot_report'
        self.images = self.gallery / 'images'
        self.images.mkdir(parents=True)
        self.run = example_run()
        self.run['images'] = ['page.png']
        (self.images / 'page.png').write_bytes(PIXEL)

    def test_standalone_report_round_trip_and_import_preserve_pixels_and_link(self):
        url = 'https://docs.example/a-b?q=blue'
        (self.gallery / 'manifest.json').write_text(json.dumps({'page.png': url}))
        output = self.root / 'report.html'
        write_dashboard(output, [self.run])
        saved = read_dashboard(output)[0]
        self.assertEqual(saved['images'], ['page.png'])
        self.assertEqual(saved['imageAssets']['page.png'], {'src': 'data:image/png;base64,' + base64.b64encode(PIXEL).decode(), 'url': url})
        manifest = json.loads(output.read_text().split(DATA_TAG, 1)[1].split('</script>', 1)[0])
        self.assertIn('imageAssets', manifest['runs'][0]['fields'])
        self.assertNotIn('imageAssets', manifest['runs'][0]['head'])
        shutil.rmtree(self.gallery)
        rewritten = self.root / 'rewritten.html'
        write_dashboard(rewritten, [saved])
        self.assertEqual(read_dashboard(rewritten)[0]['imageAssets'], saved['imageAssets'])
        destination = self.root / 'imported'
        destination.mkdir()
        imported = read_dashboard(import_report(output, destination))[0]
        self.assertEqual(imported['images'], ['page.png'])
        self.assertEqual(imported['imageAssets'], saved['imageAssets'])

    def test_missing_mapping_is_never_reconstructed_from_filename(self):
        name = 'https---docs.example-443-a-b.png'
        (self.images / name).write_bytes(PIXEL)
        assets = screenshot_assets({'images': [name, 'missing.png']}, self.root)
        self.assertEqual(assets[name]['url'], '')
        self.assertNotIn('missing.png', assets)

    def test_large_capture_set_preserves_links_and_later_attachment(self):
        url = 'https://docs.example/captured'
        (self.gallery / 'manifest.json').write_text(json.dumps({'page.png': url}))
        output = self.root / 'report.html'
        with patch('report_screenshots.MAX_EMBEDDED_BYTES', len(PIXEL) - 1):
            write_dashboard(output, [self.run])
        saved, = read_dashboard(output)
        self.assertEqual(saved['imageAssets'], {'page.png': {'url': url}})
        self.assertNotIn('data:image/png;base64,' + base64.b64encode(PIXEL).decode(), output.read_text())
        self.assertTrue((self.images / 'page.png').is_file())

        shutil.rmtree(self.gallery)
        destination = self.root / 'imported'
        destination.mkdir()
        imported, = read_dashboard(import_report(output, destination))
        self.assertEqual(imported['images'], ['page.png'])
        self.assertEqual(imported['imageAssets'], saved['imageAssets'])

    def test_legacy_report_folder_and_raw_workspace_keep_recorded_destinations(self):
        url = 'https://docs.example/a-b'
        (self.gallery / 'manifest.json').write_text(json.dumps({'page.png': url}))
        # A legacy report can have only filenames, with pixels stored beside it.
        output = self.root / 'legacy.html'
        with patch('report_dashboard.screenshot_assets', return_value={}):
            write_dashboard(output, [self.run])
        destination = self.root / 'imported'
        destination.mkdir()
        imported = read_dashboard(import_report(output, destination))[0]
        self.assertEqual(imported['imageAssets']['page.png']['url'], url)
        workspace = self.root / 'raw'
        (workspace / 'results').mkdir(parents=True)
        (workspace / 'targets.txt').write_text('docs.example\n')
        (workspace / 'results' / 'httpx_results_00.json').write_text(json.dumps({'url': url, 'status_code': 200}))
        shutil.copytree(self.images, workspace / 'results' / 'screenshots')
        (workspace / 'results' / 'screenshot_manifest_00.json').write_text(json.dumps({'page.png': url}))
        with patch('socket.socket.connect', side_effect=AssertionError('Unexpected network access')):
            current = read_dashboard(local_report(workspace, self.root / 'output'))[0]
        self.assertEqual(current['imageAssets']['page.png']['url'], url)

    def test_only_current_run_uses_sibling_files(self):
        prior = {**self.run, 'imageAssets': {'page.png': {'src': 'data:image/jpeg;base64,YWJj', 'url': 'https://prior.example/'}}}
        output = self.root / 'report.html'
        write_dashboard(output, [self.run, prior])
        current, old = read_dashboard(output)
        self.assertTrue(current['imageAssets']['page.png']['src'].startswith('data:image/png;'))
        self.assertEqual(old['imageAssets'], prior['imageAssets'])
        write_dashboard(output, [{**prior, 'images': []}])
        self.assertNotIn('imageAssets', read_dashboard(output)[0])

    def test_invalid_paths_and_sources_are_not_embedded(self):
        for name in ['../page.png', 'a/page.png', r'a\page.png', 'CON.png', 'page.svg', 'https://x.png']:
            self.assertFalse(image_name(name), name)
        run = {'images': ['page.png', '../page.png'], 'imageAssets': {
            'page.png': {'src': 'https://remote.example/file.png', 'url': 'javascript:alert(1)'},
            '../page.png': {'src': 'data:image/png;base64,YWJj', 'url': 'https://remote.example/'},
        }}
        self.assertEqual(embedded_assets(run), {})

    def test_symlink_file_is_not_read(self):
        source = self.root / 'outside.png'
        source.write_bytes(PIXEL)
        linked = self.images / 'linked.png'
        try:
            linked.symlink_to(source)
        except (OSError, NotImplementedError):
            self.skipTest('Symlinks are unavailable')
        self.assertEqual(screenshot_assets({'images': ['linked.png']}, self.root), {})

    def test_url_secrets_are_redacted_and_image_bytes_are_preserved(self):
        secret = 'screenshot-token-sentinel'
        (self.gallery / 'manifest.json').write_text(json.dumps({'page.png': 'https://docs.example/?token=' + secret}))
        output = self.root / 'report.html'
        write_dashboard(output, [self.run])
        self.assertNotIn(secret, output.read_text())
        asset = read_dashboard(output)[0]['imageAssets']['page.png']
        self.assertIn('REDACTED-', asset['url'])
        self.assertEqual(base64.b64decode(asset['src'].split(',', 1)[1]), PIXEL)

    def test_exact_sqlite_capture_manifest_and_conflicts(self):
        database = self.root / 'gowitness.sqlite3'
        with sqlite3.connect(database) as connection:
            connection.execute('CREATE TABLE results (url TEXT, filename TEXT, failed BOOLEAN)')
            connection.executemany('INSERT INTO results VALUES (?, ?, ?)', [
                ('https://docs.example/a-b', 'screenshots/page.png', 0),
                ('https://docs.example/failed', 'screenshots/failed.png', 1),
                ('https://docs.example/one', 'screenshots/conflict.png', 0),
                ('https://docs.example/two', 'screenshots/conflict.png', 0),
                ('javascript:alert(1)', 'screenshots/script.png', 0),
            ])
        result = export_manifest(database, self.root / 'screenshot_manifest_00.json')
        self.assertEqual(result['page.png'], 'https://docs.example/a-b')
        self.assertNotIn('failed.png', result)
        self.assertIsNone(result['conflict.png'])
        self.assertIsNone(result['script.png'])
        (self.root / 'screenshot_manifest_01.json').write_text(json.dumps({'page.png': 'https://docs.example/a/b', 'conflict.png': 'https://docs.example/one'}))
        result = merge_manifests(self.root, self.gallery / 'manifest.json')
        self.assertIsNone(result['page.png'])
        self.assertIsNone(result['conflict.png'])

    def test_legacy_database_and_absent_database(self):
        database = self.root / 'legacy.sqlite3'
        with sqlite3.connect(database) as connection:
            connection.execute('CREATE TABLE urls (url TEXT, screenshot_path TEXT)')
            connection.execute('INSERT INTO urls VALUES (?, ?)', ('https://docs.example/', 'screenshots/old.jpeg'))
        self.assertEqual(export_manifest(database, self.root / 'old.json'), {'old.jpeg': 'https://docs.example/'})
        missing = self.root / 'missing.sqlite3'
        self.assertEqual(export_manifest(missing, self.root / 'empty.json'), {})
        self.assertFalse(missing.exists())
