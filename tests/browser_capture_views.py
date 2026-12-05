from pathlib import Path
import json
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from browser_report_navigation import choose_report_page
from report_dashboard import write_dashboard
from test_report_codec import example_run
from test_report_screenshots import PIXEL


class CaptureViewsTests(unittest.TestCase):
    def test_local_screenshot_folder_uses_report_filenames_and_exact_manifest(self):
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            root = Path(directory)
            output = root / 'report.html'
            run = example_run()
            run['images'] = [f'capture-{i:02d}.png' for i in range(31)]
            write_dashboard(output, [run])
            exact = 'https://docs.example/captured?view=public'
            mapping = json.dumps({
                'capture-00.png': exact,
                'capture-30.png': 'javascript:alert(1)',
                'other.png': 'https://docs.example/unrelated',
            })

            browser = playwright.chromium.launch(executable_path=shutil.which('google-chrome') or shutil.which('chromium'))
            try:
                page = browser.new_page(viewport={'width': 390, 'height': 844}, offline=True)
                requests = []
                page.on('request', lambda request: requests.append(request.url))
                page.goto(output.as_uri())
                choose_report_page(page, '스크린샷')
                cards = page.locator('.gallery-card')
                expect(cards).to_have_count(30)
                page.get_by_text('이 기기의 스크린샷 연결', exact=True).click()
                folder = page.get_by_label('스크린샷 폴더 선택')
                expect(folder).to_have_js_property('webkitdirectory', True)
                # Supply the same FileList a directory selection emits. Native
                # directory enumeration through headless Chrome's automation
                # protocol can hang on hosted runners before firing change.
                folder.evaluate("""(input, {pixel, mapping}) => {
                    const files = new DataTransfer();
                    for (const name of ['capture-00.png', 'capture-30.png', 'other.png']) {
                        files.items.add(new File([Uint8Array.from(pixel)], name, {type: 'image/png'}));
                    }
                    files.items.add(new File([mapping], 'manifest.json', {type: 'application/json'}));
                    input.files = files.files;
                    input.dispatchEvent(new Event('change', {bubbles: true}));
                }""", {'pixel': list(PIXEL), 'mapping': mapping})
                expect(page.get_by_role('status').filter(has_text='2 / 31개 연결')).to_contain_text('URL 1개 연결')
                expect(cards.first.locator('img')).to_have_js_property('naturalWidth', 1)
                expect(cards.first.get_by_role('link')).to_have_attribute('href', exact)
                page.locator('#galleryList').get_by_role('button', name='다음').click()
                expect(cards).to_have_count(1)
                expect(cards.first.get_by_role('link')).to_have_count(0)
                expect(cards.first.locator('img')).to_have_js_property('naturalWidth', 1)
                self.assertFalse(any(url.startswith(('http:', 'https:')) for url in requests))
            finally:
                browser.close()
