"""Asset delivery contracts; temporary files and ASGI only, no browser."""
from pathlib import Path
import tempfile
import unittest

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from desktop.frontend_assets import frontend_response


class FrontendAssetsTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        (self.root / 'assets').mkdir()
        (self.root / 'index.html').write_text('<html><head></head><body>UI</body></html>', encoding='utf-8')
        (self.root / 'assets/app-Ab_cd-12.js').write_text('export const ready = true', encoding='utf-8')
        (self.root / 'manifest.json').write_text('{"updated":true}', encoding='utf-8')
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        @app.get('/{path:path}')
        def assets(path: str, request: Request):
            return frontend_response(self.root, path, request)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_hashed_assets_are_cached_and_conditional_reads_transfer_no_body(self):
        response = self.client.get('/assets/app-Ab_cd-12.js')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, 'export const ready = true')
        self.assertEqual(response.headers['cache-control'], 'public, max-age=31536000, immutable')
        cached = self.client.get('/assets/app-Ab_cd-12.js', headers={'If-None-Match': response.headers['etag']})
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.content, b'')
        weak = self.client.get('/assets/app-Ab_cd-12.js', headers={'If-None-Match': 'W/' + response.headers['etag']})
        self.assertEqual(weak.status_code, 304)

    def test_html_remains_fresh_and_unversioned_files_require_revalidation(self):
        for route in ('/', '/index.html', '/resume/people'):
            response = self.client.get(route)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertIn('window.__offerDesktop=true', response.text)
        response = self.client.get('/manifest.json')
        self.assertEqual(response.headers['cache-control'], 'no-cache')
        (self.root / 'manifest.json').write_text('{"updated":"new content"}', encoding='utf-8')
        changed = self.client.get('/manifest.json', headers={'If-None-Match': response.headers['etag']})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json(), {'updated': 'new content'})

    def test_unknown_assets_api_paths_and_parent_paths_are_not_spa_fallbacks(self):
        for route in ('/assets/missing.js', '/api/missing', '/%2e%2e/hidden.txt'):
            self.assertEqual(self.client.get(route).status_code, 404)

    def test_missing_frontend_bundle_reports_unavailable_instead_of_serving_empty_ui(self):
        (self.root / 'index.html').unlink()
        response = self.client.get('/resume/people')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {'detail': '管理界面尚未打包'})
