from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
PREFIX = '/fde-tools-relay-mcp-agent/'


class PrefixHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith(PREFIX):
            self.send_error(404)
            return
        self.path = '/' + self.path[len(PREFIX):]
        super().do_GET()

    def log_message(self, format, *args):
        pass


class PublicPagesBrowserTests(unittest.TestCase):
    capture_screenshots = False

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), partial(PrefixHandler, directory=str(ROOT / 'docs')))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}{PREFIX}'
        cls.playwright = None
        try:
            cls.playwright = sync_playwright().start()
            channel = None if Path(cls.playwright.chromium.executable_path).is_file() else 'chrome'
            cls.browser = cls.playwright.chromium.launch(channel=channel)
        except Exception:
            if cls.playwright is not None:
                cls.playwright.stop()
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.context = self.browser.new_context(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
        self.page = self.context.new_page()
        self.errors = []
        self.requests = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.on('request', lambda request: self.requests.append(request.url))

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.errors, [])
        for request in self.requests:
            with self.subTest(request=request):
                self.assertEqual(urlsplit(request).netloc, urlsplit(self.base).netloc)
                self.assertTrue(urlsplit(request).path.startswith(PREFIX))
                self.assertNotIn('/api/', request)

    def test_install_selector_and_entry_links(self):
        self.page.goto(self.base)
        for client in ('codex', 'claude', 'cursor', 'workbuddy', 'generic'):
            for platform, python in (('windows', 'python'), ('unix', 'python3')):
                self.page.locator(f'[data-client="{client}"]').click()
                self.page.locator(f'[data-os="{platform}"]').click()
                expect(self.page.locator('#install-command')).to_contain_text(f'{python} scripts/setup.py install --client {client}')
                expect(self.page.locator('#install-prompt')).to_contain_text(f'install --client {client}')
                expect(self.page.locator(f'[data-client="{client}"]')).to_have_attribute('aria-pressed', 'true')
        self.page.get_by_role('link', name='体验在线演示').click()
        expect(self.page.locator('#tasks-view')).to_be_visible()
        self.assertEqual(urlsplit(self.page.url).path, PREFIX + 'demo/')

    def test_templates_pause_resume_completion_and_reset(self):
        self.page.goto(self.base + 'demo/')
        for template in ('software', 'web', 'mobile'):
            self.page.locator(f'[data-template="{template}"]').click()
            expect(self.page.locator('#step-list .done')).to_have_count(1)
            self.page.locator('#pause-task').click()
            expect(self.page.locator('#task-status')).to_contain_text('等待输入')
            expect(self.page.locator('#advance-task')).to_be_disabled()
            expect(self.page.locator('#step-list .done')).to_have_count(1)
            self.page.locator('#pause-task').click()
            for completed in (2, 3, 4):
                self.page.locator('#advance-task').click()
                expect(self.page.locator('#step-list .done')).to_have_count(completed)
            expect(self.page.locator('#task-status')).to_have_text('演示已完成')
            expect(self.page.locator('#advance-task')).to_be_disabled()
            expect(self.page.locator('#pause-task')).to_be_disabled()
            self.page.locator('#step-list').get_by_role('link', name='查看验证证据').click()
            expect(self.page.locator('#evidence-view')).to_be_visible()
            self.page.get_by_role('link', name='任务工作台').click()
            self.page.locator('#reset-task').click()
            expect(self.page.locator('#step-list .done')).to_have_count(1)
            expect(self.page.locator('#advance-task')).to_be_enabled()
        self.page.reload()
        expect(self.page.locator('[data-template="software"]')).to_have_attribute('aria-pressed', 'true')
        expect(self.page.locator('#step-list .done')).to_have_count(1)

    def test_search_source_versions_and_evidence_round_trip(self):
        self.page.goto(self.base + 'demo/#library')
        expect(self.page.locator('#knowledge-list button')).to_have_count(6)
        self.page.locator('#knowledge-group').select_option('web')
        expect(self.page.locator('#knowledge-list button')).to_have_count(2)
        self.page.locator('#knowledge-search').fill('<img src=x onerror=alert(1)>')
        expect(self.page.locator('#knowledge-list button')).to_have_count(0)
        expect(self.page.locator('#document-detail h2')).to_have_text('没有匹配的资料')
        expect(self.page.locator('#library-view img')).to_have_count(0)
        self.page.locator('#clear-search').click()
        self.page.locator('#knowledge-search').fill('筛选')
        self.page.locator('[data-record-id="pagination-memory"]').click()
        self.page.locator('#document-detail').get_by_role('button', name='阅读来源文档').click()
        expect(self.page.locator('#document-detail h2')).to_have_text('列表分页与空结果处理记录')
        expect(self.page.locator('#document-detail .detail-reference')).to_contain_text('@v2')
        self.assertGreater(len(self.page.locator('#document-detail pre').inner_text().splitlines()), 1)
        self.page.locator('#knowledge-group').select_option('mobile')
        self.page.locator('[data-record-id="build-memory"]').click()
        expect(self.page.locator('#document-detail .detail-reference')).to_contain_text('@v1')
        expect(self.page.locator('#document-detail')).to_contain_text('待复核')
        self.page.locator('#document-detail').get_by_role('button', name='查看验证证据').click()
        expect(self.page.locator('#evidence-detail h2')).to_have_text('两个示例构建的静态对照')
        self.page.locator('#evidence-detail').get_by_role('button', name='查看关联文档').click()
        expect(self.page.locator('#document-detail h2')).to_have_text('授权样本的构建核对清单')
        expect(self.page.locator('#document-detail .detail-reference')).to_contain_text('@v2')

    def test_small_viewports_hash_routes_and_keyboard_navigation(self):
        screenshots = Path(tempfile.mkdtemp(prefix='relay-pages-qa-')) if self.capture_screenshots else None
        if screenshots:
            print(f'\nScreenshots: {screenshots}', flush=True)
        for width in (1440, 1024, 820, 768, 390, 320):
            self.page.set_viewport_size({'width': width, 'height': 900})
            for route in ('', 'demo/', 'demo/#library', 'demo/#evidence'):
                with self.subTest(width=width, route=route):
                    self.page.goto('about:blank')
                    response = self.page.goto(self.base + route)
                    self.assertEqual(response.status, 200)
                    self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'))
                    expect(self.page.get_by_role('heading', level=1)).to_be_visible()
                    self.assertEqual(self.page.evaluate('window.scrollY'), 0)
                    if screenshots and width in (1440, 390):
                        name = route.split('#')[-1] if '#' in route else 'tasks' if route else 'home'
                        self.page.screenshot(path=str(screenshots / f'{name}-{width}.png'), full_page=False)
                    if '#' not in route:
                        self.page.keyboard.press('Tab')
                        expect(self.page.locator('.skip-link')).to_be_focused()
        self.page.goto(self.base + 'demo/#unknown')
        expect(self.page.locator('#tasks-view')).to_be_visible()
        self.page.get_by_role('link', name='分组资料库').click()
        self.page.get_by_role('link', name='执行证据', exact=True).click()
        self.page.go_back()
        expect(self.page.locator('#library-view')).to_be_visible()


if __name__ == '__main__':
    if '--screenshots' in sys.argv:
        PublicPagesBrowserTests.capture_screenshots = True
        sys.argv.remove('--screenshots')
    unittest.main(argv=sys.argv)
