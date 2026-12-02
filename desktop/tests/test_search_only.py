from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT/'collector'), str(ROOT/'backend')]
from fastapi import FastAPI
from fastapi.testclient import TestClient
from desktop.media_api import create_router
from desktop.media_store import MediaStore


class SearchOnlyTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = MediaStore(Path(root.name) / 'media.sqlite3')

    def test_only_search_uses_the_form_once_without_creating_a_task_or_post(self):
        app = FastAPI()
        search = AsyncMock(return_value='https://www.douyin.com/jingxuan/search/环平保险')
        app.include_router(create_router(lambda: True, lambda: self.store))
        client = TestClient(app)
        from unittest.mock import patch
        with patch('desktop.media_api.search_douyin_page', search, create=True):
            path = '/api/desktop/media/sources/douyin/search'
            result = client.post(path, json={'keyword':' 环平保险 '})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()['url'], 'https://www.douyin.com/jingxuan/search/环平保险')
            self.assertEqual(client.post(path, json={'keyword':'环平'}).status_code, 429)
        search.assert_awaited_once_with('环平保险')
        self.assertEqual(self.store.tasks('douyin')['total'], 0)
        self.assertEqual(self.store.posts('douyin')['total'], 0)
        with self.store.connect() as db:
            row = db.execute('SELECT kind,outcome FROM safety_actions').fetchone()
            self.assertEqual(tuple(row), ('manual_search','acknowledged'))

    def test_collection_queued_during_manual_input_waits_until_it_is_released(self):
        reservation = self.store.reserve_manual_search()
        task = self.store.enqueue('douyin', '环平保险', {})
        self.assertIsNone(self.store.claim())
        self.store.finish_action(reservation['action_id'], 'acknowledged')
        self.assertEqual(self.store.claim()['id'], task['id'])
        self.assertEqual(self.store.reserve_manual_search()['reason'], 'platform_busy')

    def test_toutiao_search_uses_its_own_budget_and_does_not_create_records(self):
        from unittest.mock import patch
        self.store.set_blocked('douyin', True)
        app = FastAPI()
        app.include_router(create_router(lambda: True, lambda: self.store))
        url = 'https://so.toutiao.com/search?keyword=环平保险'
        with patch('desktop.media_api.search_toutiao_page', AsyncMock(return_value=url), create=True) as search:
            result = TestClient(app).post('/api/desktop/media/sources/toutiao/search', json={'keyword':'环平保险'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['url'], url)
        search.assert_awaited_once_with('环平保险')
        self.assertEqual(self.store.tasks('toutiao')['total'], 0)
        self.assertEqual(self.store.posts('toutiao')['total'], 0)
        with self.store.connect() as db:
            self.assertEqual(tuple(db.execute('SELECT platform,outcome FROM safety_actions').fetchone()), ('toutiao','acknowledged'))

    def test_site_cooldown_is_shared_and_does_not_create_a_task(self):
        import time
        deadline = time.time() + 900
        self.store.defer_until('douyin', deadline)
        self.assertEqual(self.store.reserve_manual_search(), {'state':'wait','until':deadline})
        self.assertEqual(self.store.tasks('douyin')['total'], 0)
