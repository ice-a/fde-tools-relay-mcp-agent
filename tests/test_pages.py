from html.parser import HTMLParser
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / 'docs'


class PageParser(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.ids = []
        self.links = []
        self.routes = []
        self.feed(path.read_text(encoding='utf-8'))

    def handle_starttag(self, tag, attributes):
        values = dict(attributes)
        if 'id' in values:
            self.ids.append(values['id'])
        if tag == 'a' and 'data-view' in values:
            self.routes.append(values['data-view'])
        for attribute in ('src', 'href'):
            if values.get(attribute):
                self.links.append((tag, attribute, values[attribute]))


class PublicPagesTests(unittest.TestCase):
    def test_relative_links_and_fragments_work_under_repository_prefix(self):
        pages = [DOCS / 'index.html', DOCS / 'demo' / 'index.html']
        for path in pages:
            parser = PageParser(path)
            with self.subTest(page=path.relative_to(DOCS)):
                self.assertEqual(len(parser.ids), len(set(parser.ids)), 'Duplicate HTML IDs')
            for tag, attribute, value in parser.links:
                target = urlsplit(value)
                if target.scheme or target.netloc:
                    continue
                with self.subTest(page=path.name, tag=tag, link=value):
                    self.assertFalse(target.path.startswith('/'), 'Absolute paths break project Pages')
                    destination = (path.parent / unquote(target.path)).resolve() if target.path else path
                    self.assertTrue(destination.is_relative_to(DOCS.resolve()), 'Link escapes public site')
                    if destination.is_dir():
                        destination /= 'index.html'
                    self.assertTrue(destination.is_file(), f'Missing resource: {destination}')
                    if target.fragment and destination.suffix == '.html':
                        page = PageParser(destination)
                        self.assertIn(unquote(target.fragment), page.ids + page.routes)

    def test_demo_routes_have_views_without_native_fragment_scrolling(self):
        page = PageParser(DOCS / 'demo' / 'index.html')
        self.assertEqual(set(page.routes), {'tasks', 'library', 'evidence'})
        for route in page.routes:
            with self.subTest(route=route):
                self.assertIn(f'{route}-view', page.ids)
                self.assertNotIn(route, page.ids)

    def test_demo_has_only_local_styles_and_scripts(self):
        parser = PageParser(DOCS / 'demo' / 'index.html')
        assets = [value for tag, attribute, value in parser.links if attribute == 'src' or value.endswith('.css')]
        self.assertTrue(assets)
        for value in assets:
            with self.subTest(asset=value):
                self.assertFalse(urlsplit(value).scheme)
                self.assertFalse(value.startswith('//'))

    def test_demo_does_not_import_private_runtime(self):
        script = (DOCS / 'demo' / 'demo.js').read_text(encoding='utf-8')
        for forbidden in ('fetch(', 'XMLHttpRequest', 'WebSocket(', 'EventSource(', 'localhost', '127.0.0.1', 'localStorage', 'sessionStorage', 'innerHTML'):
            with self.subTest(expression=forbidden):
                self.assertNotIn(forbidden, script)

    def test_workflow_stages_public_files_instead_of_entire_docs_folder(self):
        workflow = (ROOT / '.github' / 'workflows' / 'pages.yml').read_text(encoding='utf-8')
        self.assertIn('path: _site', workflow)
        self.assertNotIn('path: docs', workflow)
        self.assertIn('test_pages.py', workflow)
        self.assertIn('docs/demo/index.html docs/demo/demo.css docs/demo/demo.js', workflow)


if __name__ == '__main__':
    unittest.main()
