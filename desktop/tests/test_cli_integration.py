"""CLI -> real API -> disposable SQLite. No collector or platform requests."""
import contextlib
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import APIRouter, FastAPI, Header
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'backend'), str(ROOT / 'collector')]
from desktop.cli import main
from desktop.cli.client import LocalClient
from desktop.media_api import create_router
from desktop.media_store import MediaStore
from desktop.oa_auth import OAIdentity


class CliIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'runtime.json').write_text('{"server_port":12345}')
        self.enabled = True
        def oa(request):
            if request.headers.get('authorization') != 'Bearer cli-test-oa':
                return httpx.Response(401, json={})
            return httpx.Response(200, json={'id':1, 'role':'admin', 'enabled':self.enabled, 'display_name':'测试'})
        self.identity = OAIdentity(transport=httpx.MockTransport(oa))
        def user(authorization: str = Header('')):
            return self.identity.member(authorization.removeprefix('Bearer '))
        self.user = user
        self.store = MediaStore(self.root / 'media.sqlite3')
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.app.include_router(create_router(user, lambda: self.store))
        self.api = TestClient(self.app)
        self.addCleanup(self.api.close)

    def invoke(self, argv, token='cli-test-oa'):
        def handler(request):
            response = self.api.request(request.method, str(request.url), headers=request.headers, content=request.content)
            return httpx.Response(response.status_code, headers=response.headers, content=response.content)
        def client(): return LocalClient(root=self.root, transport=httpx.MockTransport(handler))
        output = io.StringIO()
        with patch('desktop.cli.client.load_session', return_value=token), contextlib.redirect_stdout(output):
            code = main(argv, client_factory=client)
        data = json.loads(output.getvalue())
        if code == 0: self.assertTrue(data['ok'])
        return code, data

    def test_media_task_incremental_results_pause_export_and_safety(self):
        arguments = ['media', 'tasks', 'create', 'weibo', ' 半糖 ', '--max-items', '10', '--max-scrolls', '0']
        code, result = self.invoke(arguments)
        self.assertEqual(code, 0)
        task_id = result['data']['id']
        _, again = self.invoke(arguments)
        self.assertEqual(again['data']['id'], task_id)
        _, listed = self.invoke(['media', 'tasks', 'list', 'weibo'])
        self.assertEqual(listed['data']['total'], 1)
        task = self.store.claim()
        self.assertEqual(task['options']['max_items'], 10)
        self.assertEqual(task['options']['max_scrolls'], 0)
        row = dict(platform_id='fixture-1', title='=danger', content='半糖服务体验记录', author='测试',
                   source_url='https://m.weibo.cn/detail/fixture-1')
        self.store.ingest(task_id, [row, row])
        _, listed = self.invoke(['media', 'posts', 'list', 'weibo', '--task-id', str(task_id)])
        self.assertEqual(listed['data']['total'], 1)
        post_id = listed['data']['items'][0]['id']
        _, detail = self.invoke(['media', 'posts', 'show', str(post_id)])
        self.assertEqual(detail['data']['content'], row['content'])
        _, paused = self.invoke(['media', 'tasks', 'pause', str(task_id)])
        self.assertEqual(paused['data']['cancel_requested'], 1)
        self.assertFalse(self.store.checkpoint(task_id))
        self.store.finish(task_id, 'done', 'target_reached')
        _, paused = self.invoke(['media', 'tasks', 'show', str(task_id)])
        self.assertEqual(paused['data']['status'], 'paused')
        target = self.root / 'result.csv'
        code, exported = self.invoke(['media', 'posts', 'export', 'weibo', '--task-id', str(task_id), '--output', str(target)])
        self.assertEqual(code, 0)
        self.assertEqual(exported['data']['path'], str(target))
        rows = list(csv.reader(io.StringIO(target.read_text(encoding='utf-8-sig'))))
        self.assertEqual(rows[1][1], "'=danger")
        self.assertEqual(rows[1][2], row['content'])
        self.assertEqual(rows[1][-1], row['source_url'])
        _, rerun = self.invoke(['media', 'tasks', 'rerun', str(task_id)])
        self.assertNotEqual(rerun['data']['id'], task_id)
        self.assertEqual(rerun['data']['options']['max_items'], 10)
        self.store.set_blocked('weibo', True, 'verification')
        before = self.store.tasks('weibo')['total']
        code, denied = self.invoke(['media', 'tasks', 'create', 'weibo', '环平'])
        self.assertEqual((code, denied['error']['code']), (5, 'conflict'))
        self.assertEqual(self.store.tasks('weibo')['total'], before)
        self.assertTrue(next(s for s in self.store.sources() if s['platform']=='weibo')['blocked'])

    def test_oa_rejection_prevents_task_writes(self):
        code, denied = self.invoke(['media', 'tasks', 'create', 'weibo', '半糖'], token='invalid-token')
        self.assertEqual((code, denied['error']['code']), (4, 'login_required'))
        self.assertEqual(self.store.tasks('weibo')['total'], 0)
        self.enabled = False
        code, denied = self.invoke(['media', 'tasks', 'create', 'weibo', '半糖'])
        self.assertEqual((code, denied['error']['code']), (4, 'permission_denied'))
        self.assertEqual(self.store.tasks('weibo')['total'], 0)

    def test_boss_routes_preserve_track_jd_incremental_ids_and_cancel(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from app import main as backend, company_crud
        from app.database import Base, get_db
        from app.config import settings
        from app.models import CollectTask
        engine = create_engine('sqlite:///' + str(self.root / 'boss.sqlite3'))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)
        def database():
            with session() as db: yield db
        # Reuse real endpoint functions without backend startup or workers.
        router = APIRouter()
        router.routes.extend(route for route in backend.app.routes if getattr(route, 'path', '').startswith(
            ('/api/company/', '/api/collect/tasks', '/api/candidates', '/api/resume/persons')))
        self.app.include_router(router)
        self.app.dependency_overrides[get_db] = database
        self.app.dependency_overrides[backend.current_user] = self.user
        brand = 'fixture-brand~~'
        with session() as db:
            company_crud.add_watch(db, brand, '', '', '测试企业', '')
            company_crud.save_snapshot(db, brand, '测试企业', [dict(job_id='job-1~', job_name='运营', city_name='北京')], '130000')
            company_crud.save_job_jds(db, brand, '130000', [dict(job_id='job-1~', post_description='半糖相关行业经验')])
        _, companies = self.invoke(['boss', 'companies'])
        self.assertEqual(companies['data']['items'][0]['brand_id'], brand)
        _, jobs = self.invoke(['boss', 'jobs', brand, '--position', '130000'])
        self.assertEqual(jobs['data']['jobs'][0]['job_id'], 'job-1~')
        self.assertEqual(jobs['data']['jobs'][0]['city_name'], '北京')
        _, detail = self.invoke(['boss', 'jd', brand, 'job-1~'])
        self.assertEqual(detail['data']['post_description'], '半糖相关行业经验')
        with patch.object(settings, 'collector_embedded_browser', True):
            code, created = self.invoke(['boss', 'tasks', 'company', brand, '--position', '130000'])
        self.assertEqual(code, 0)
        task_id = created['data']['id']
        self.assertEqual(created['data']['target_node'], 'desktop-company')
        self.assertEqual(created['data']['params']['tracks'], [{'position_lv1':'130000', 'known_job_ids':['job-1~']}])
        code, denied = self.invoke(['boss', 'tasks', 'company', brand, '--position', '130000'])
        self.assertEqual((code, denied['error']['code']), (5, 'conflict'))
        with session() as db:
            db.get(CollectTask, task_id).status = 'running'
            db.commit()
        code, _ = self.invoke(['boss', 'tasks', 'cancel', str(task_id)])
        self.assertEqual(code, 0)
        with session() as db: self.assertEqual(db.get(CollectTask, task_id).status, 'failed')


if __name__ == '__main__': unittest.main()
