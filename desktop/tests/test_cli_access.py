"""Embedded access policies and native Windows helper; isolated data only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'backend')]


class EmbeddedAccessTest(unittest.TestCase):
    def setUp(self):
        from desktop.cli.access import LocalAIAccess
        from desktop.cli.access_api import create_router
        self.folder = tempfile.TemporaryDirectory(prefix='offer-cli-access-')
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.identity = Mock()
        self.identity.member.return_value = {'id':1, 'display_name':'test', 'role':'admin'}
        self.session = Mock()
        self.session.load.return_value = 'PRIVATE-OA-TOKEN'
        self.sent = []
        from desktop.cli.client import LocalClient
        def handler(request):
            self.sent.append(request)
            return httpx.Response(200, json={'id':19, 'status':'pending'})
        self.access = LocalAIAccess(self.root, 12345, self.identity, self.session,
            client_factory=lambda token: LocalClient(port=12345, token=token, transport=httpx.MockTransport(handler)))
        self.addCleanup(self.access.close)
        def user(): return 'test'
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.app.include_router(create_router(user, self.access, self.identity))
        self.api = TestClient(self.app, base_url='http://127.0.0.1:12345', client=('127.0.0.1', 123))
        self.addCleanup(self.api.close)

    def enable(self, writes=False):
        return self.access.configure(True, writes, self.identity.member.return_value)

    def command(self, argv, **headers):
        return self.api.post('/api/desktop/local-cli/execute', json={'argv':argv},
                             headers={'authorization':'Bearer '+self.access.secret, **headers})

    def test_app_automatically_installs_helper_without_exposing_oa_credentials(self):
        from desktop.cli.access import LocalAIAccess
        with tempfile.TemporaryDirectory(prefix='offer-cli-access-') as folder:
            root = Path(folder)
            access = LocalAIAccess(root, 12345, Mock(), Mock())
            self.assertTrue((root / 'cli' / 'offer-cli.cmd').is_file())
            self.assertTrue((root / 'cli' / 'offer-cli.ps1').is_file())
            self.assertEqual(access.state()['enabled'], False)
            self.assertFalse((root / 'ai-cli.json').exists())

    def test_query_and_task_control_require_explicit_grants_and_apply(self):
        self.assertEqual(self.command(['status']).status_code, 401)
        self.enable()
        code = self.command(['media', 'tasks', 'create', 'weibo', '半糖']).json()
        self.assertTrue(code['data']['dry_run'])
        self.assertEqual(self.sent, [])
        denied = self.command(['--apply', 'media', 'tasks', 'create', 'weibo', '半糖'])
        self.assertEqual(denied.status_code, 403)
        self.enable(writes=True)
        response = self.command(['--apply', 'media', 'tasks', 'create', 'weibo', '半糖'])
        self.assertEqual(response.json()['data']['id'], 19)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(json.loads(self.sent[0].content)['keyword'], '半糖')
        self.assertEqual(self.sent[0].headers['authorization'], 'Bearer PRIVATE-OA-TOKEN')
        self.assertNotIn('PRIVATE-OA-TOKEN', (self.root/'ai-cli.json').read_text())
        self.assertNotIn('PRIVATE-OA-TOKEN', (self.root/'logs'/'cli-audit.jsonl').read_text())

    def test_revocation_logout_account_change_and_stale_credentials(self):
        self.enable(writes=True)
        previous = self.access.secret
        self.access.configure(False, False, {'id':1})
        self.assertFalse(self.access.discovery.exists())
        self.enable()
        self.assertEqual(self.command(['status'], authorization='Bearer '+previous).status_code, 401)
        self.access.session_changed('', None)
        self.assertFalse(self.access.state()['task_control'])
        self.assertFalse(self.access.state()['enabled'])
        self.enable(writes=True)
        self.identity.member.return_value = {'id':2}
        self.assertEqual(self.command(['status']).status_code, 403)
        self.assertFalse(self.access.discovery.exists())
        self.assertEqual(self.sent, [])

    def test_browser_origin_remote_host_bad_body_and_parallel_calls_are_rejected(self):
        self.enable()
        for headers in ({'origin':'null'}, {'referer':'http://127.0.0.1:12345'}, {'sec-fetch-site':'same-origin'},
                        {'cookie':'a=b'}, {'host':'evil.example'}):
            self.assertEqual(self.command(['status'], **headers).status_code, 403)
        self.access.active.acquire()
        try: self.assertEqual(self.command(['status']).status_code, 429)
        finally: self.access.active.release()
        for body, status in [({'argv':'status'},422), ({'argv':[]},422), ({'argv':['status']*129},422),
                             ({'argv':['status'],'url':'https://evil.example'},422), ({'argv':['x'*17000]},413)]:
            result=self.api.post('/api/desktop/local-cli/execute', json=body,
                headers={'authorization':'Bearer '+self.access.secret})
            self.assertEqual(result.status_code,status)
        self.assertEqual(self.sent, [])

    def test_rate_limit_and_expired_oa_cannot_write(self):
        self.enable(writes=True)
        for _ in range(60): self.assertEqual(self.command(['capabilities']).status_code,200)
        self.assertEqual(self.command(['status']).status_code,429)
        self.access.rate.clear()
        self.identity.member.side_effect=HTTPException(401,'expired')
        self.assertEqual(self.command(['--apply','media','tasks','pause','1']).status_code,401)
        self.assertFalse(self.access.state()['enabled'])
        self.assertEqual(self.sent, [])

    def test_ui_permissions_and_close_preserve_preferences_but_remove_capability(self):
        self.assertEqual(self.api.put('/api/desktop/ai-access', json={'enabled':True, 'task_control':True},
            headers={'authorization':'Bearer wrong-token'}).status_code,403)
        self.enable(writes=True)
        old_credential = self.access.secret
        self.assertEqual(self.api.put('/api/desktop/ai-access', json={'enabled':False, 'task_control':True},
            headers={'authorization':'Bearer PRIVATE-OA-TOKEN'}).status_code,200)
        self.assertFalse(self.access.state()['task_control'])
        self.assertFalse(self.access.state()['enabled'])
        self.assertEqual(self.command(['status'], authorization='Bearer '+old_credential).status_code,403)
        self.assertFalse(self.access.discovery.exists())
        self.enable()
        self.access.close()
        self.assertTrue(json.loads((self.root/'ai-access.json').read_text())['enabled'])
        self.assertFalse(self.access.discovery.exists())

    def test_restart_restores_same_member_but_rejects_changed_or_expired_identity(self):
        from desktop.cli.access import LocalAIAccess
        self.enable(writes=True)
        old = self.access.secret
        self.access.close()
        restored = LocalAIAccess(self.root, 12345, self.identity, self.session)
        self.addCleanup(restored.close)
        self.assertTrue(restored.state()['task_control'])
        self.assertNotEqual(restored.secret, old)
        restored.close()
        self.identity.member.return_value = {'id':2}
        changed = LocalAIAccess(self.root, 12345, self.identity, self.session)
        self.addCleanup(changed.close)
        self.assertFalse(changed.state()['enabled'])
        self.identity.member.return_value = {'id':1}
        changed.configure(True,False,{'id':1})
        changed.close()
        self.identity.member.side_effect = HTTPException(401,'expired')
        expired = LocalAIAccess(self.root,12345,self.identity,self.session)
        self.addCleanup(expired.close)
        self.assertFalse(expired.state()['enabled'])

    def test_optional_cli_failure_does_not_break_application_or_reset_corrupt_preferences(self):
        from desktop.cli.access import LocalAIAccess
        self.access.close()
        prefs = self.root/'ai-access.json'
        prefs.write_text('{corrupted',encoding='utf-8')
        broken=LocalAIAccess(self.root,12345,self.identity,self.session)
        self.addCleanup(broken.close)
        self.assertFalse(broken.state()['enabled'])
        self.assertTrue(broken.state()['error'])
        self.assertEqual(prefs.read_text(encoding='utf-8'),'{corrupted')
        with self.assertRaises(HTTPException): broken.configure(True,True,{'id':1})
        with tempfile.TemporaryDirectory(prefix='offer-cli-failure-') as folder:
            root=Path(folder)
            (root/'cli').write_text('blocked directory')
            blocked=LocalAIAccess(root,12345,self.identity,self.session)
            self.assertTrue(blocked.state()['error'])
            self.assertFalse(blocked.state()['running'])
            blocked.close()

    def test_native_windows_helper_uses_embedded_server_without_python_or_node(self):
        import uvicorn
        from desktop import state
        from desktop.cli.access import LocalAIAccess
        from desktop.cli.access_api import create_router
        from desktop.media_api import create_router as media_router
        from desktop.media_store import MediaStore
        port = state.free_port()
        app = FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        access = LocalAIAccess(self.root, port, self.identity, self.session)
        self.addCleanup(access.close)
        def user(authorization: str=Header('')):
            if authorization!='Bearer PRIVATE-OA-TOKEN': raise HTTPException(401)
            return 'test'
        store = MediaStore(self.root/'native-media.sqlite3')
        app.include_router(media_router(user,lambda:store))
        app.include_router(create_router(user, access, self.identity))
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1',port=port,log_config=None,access_log=False))
        thread = threading.Thread(target=server.run,daemon=True)
        thread.start()
        def stop():
            server.should_exit=True
            thread.join(10)
            self.assertFalse(thread.is_alive())
        self.addCleanup(stop)
        deadline = time.monotonic()+10
        while not server.started and time.monotonic()<deadline: time.sleep(.02)
        self.assertTrue(server.started)
        access.configure(True,True,{'id':1})
        environment={**os.environ, 'OFFER_DESKTOP_DATA':str(self.root)}
        launcher = self.root/'cli'/'offer-cli.cmd'
        def invoke(args):
            process=subprocess.run(['cmd','/d','/c',str(launcher),*args],env=environment,
                capture_output=True,encoding='utf-8',timeout=20)
            return process.returncode,json.loads(process.stdout)
        code,result=invoke(['capabilities'])
        self.assertEqual(code,0,result)
        self.assertEqual(len(result['data']['commands']),29)
        self.assertIn('media search', {item['command'] for item in result['data']['commands']})
        arguments=['media','tasks','create','weibo','半糖','--max-items','10','--max-scrolls','0']
        code,result=invoke(arguments)
        self.assertEqual(code,0,result)
        self.assertTrue(result['data']['dry_run'])
        self.assertEqual(store.tasks('weibo')['total'],0)
        code,result=invoke(['--apply',*arguments])
        self.assertEqual(code,0,result)
        self.assertEqual(store.tasks('weibo')['total'],1)
        task=store.claim()
        store.ingest(task['id'],[dict(platform_id='native1',title='=formula',content='半糖正文',author='测试',
                                    source_url='https://m.weibo.cn/detail/native1')])
        baidu=store.enqueue('baidu','环平保险',{})
        with store.connect() as db: db.execute("UPDATE tasks SET status='running' WHERE id=?",(baidu['id'],))
        store.related.ingest_page(baidu['id'],{'page':0,'url':'https://www.baidu.com/s?wd=环平保险',
            'related_searches':[dict(term='环平保险客服热线',url='https://www.baidu.com/s?wd=环平保险客服热线',region='right',position=1)]},[])
        store.finish(baidu['id'],'done')
        store.baidu_results.archive(baidu['id'])
        code,result=invoke(['media','tasks','results',str(baidu['id'])])
        self.assertEqual(code,0,result)
        self.assertTrue(result['data']['snapshot_complete'])
        self.assertEqual(result['data']['archive']['state'],'saved')
        self.assertTrue(Path(result['data']['archive']['path']).is_file())
        code,result=invoke(['media','related','list','baidu','--task-id',str(baidu['id'])])
        self.assertEqual(code,0,result)
        self.assertEqual(result['data']['items'][0]['term'],'环平保险客服热线')
        code,result=invoke(['media','related','export','baidu','--output',str(self.root/'related.csv')])
        self.assertEqual(code,0,result)
        self.assertIn('环平保险客服热线',(self.root/'related.csv').read_text(encoding='utf-8-sig'))
        target=self.root/'native.csv'
        code,result=invoke(['media','posts','export','weibo','--output',str(target)])
        self.assertEqual(code,0,result)
        self.assertIn('半糖正文',target.read_text(encoding='utf-8-sig'))
        self.assertIn("'=formula",target.read_text(encoding='utf-8-sig'))
        before=target.read_bytes()
        code,_=invoke(['media','posts','export','weibo','--output',str(target)])
        self.assertNotEqual(code,0)
        self.assertEqual(target.read_bytes(),before)
        self.assertEqual(list(self.root.glob('.offer-cli-*.tmp')),[])


if __name__ == '__main__': unittest.main()
