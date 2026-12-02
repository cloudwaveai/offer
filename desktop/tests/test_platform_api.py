import unittest
from pathlib import Path
import tempfile
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from desktop.platform_api import create_router, status_reader
from desktop.media_api import create_router as media_router
from desktop.media_store import MediaStore


class PlatformAPITest(unittest.TestCase):
    def fixture(self, response=None):
        actions = []
        snapshot = {'items': [{'platform': key, 'available': True, 'blocked': False,
            'login': {'state': 'saved', 'checked_at': '2026-11-25T08:00:00+00:00',
                      'cookie': 'SECRET-COOKIE', 'token': 'SECRET-TOKEN'}}
            for key in ('boss', 'douyin', 'weibo', 'toutiao', 'baidu')]}
        def dispatch(action, payload):
            actions.append((action, payload))
            return snapshot if response is None else response
        def user(authorization: str = Header(default='')):
            if authorization != 'Bearer local-member': raise HTTPException(401)
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.include_router(create_router(user, status_reader(dispatch)))
        client = TestClient(app)
        self.addCleanup(client.close)
        return client, actions

    def test_authenticated_snapshot_omits_credentials_and_never_opens_a_platform(self):
        client, actions = self.fixture()
        self.assertEqual(client.get('/api/desktop/platforms').status_code, 401)
        self.assertEqual(actions, [])
        response = client.get('/api/desktop/platforms', headers={'Authorization': 'Bearer local-member'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['items']), 5)
        self.assertEqual(response.json()['items'][0]['login']['state'], 'saved')
        self.assertNotIn('SECRET', response.text)
        self.assertEqual(actions, [('platform-status', {'refresh': False})])

    def test_manual_check_only_requests_local_read_and_invalid_host_data_is_not_success(self):
        client, actions = self.fixture()
        headers = {'Authorization': 'Bearer local-member'}
        self.assertEqual(client.post('/api/desktop/platforms/check', headers=headers).status_code, 200)
        self.assertEqual(actions, [('platform-status', {'refresh': True})])
        broken, _ = self.fixture({'items': 'invalid'})
        self.assertEqual(broken.get('/api/desktop/platforms', headers=headers).status_code, 503)

    def test_media_sources_use_internal_capability_and_login_record_without_worker_online(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MediaStore(Path(directory) / 'media.sqlite3')
            app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
            states = {'items': [{'platform': key, 'available': True, 'blocked': False,
                'login': {'state': 'saved'}} for key in ('douyin', 'weibo', 'toutiao', 'baidu')]}
            app.include_router(media_router(lambda: True, lambda: store, status_provider=lambda: states))
            with TestClient(app) as client:
                response = client.get('/api/desktop/media/sources')
                self.assertEqual(response.status_code, 200)
                self.assertTrue(all(item['available'] and item['login']['state'] == 'saved' for item in response.json()['items']))
                self.assertTrue(all('worker_online' not in item for item in response.json()['items']))
