"""TV identity contract; no real OAuth requests or user data."""
import sys
from pathlib import Path
import unittest
import tempfile
import httpx
from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'backend'))
from desktop.oa_auth import OAIdentity, create_router
from desktop.oa_session import OASession


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self.clock=[10.0];self.calls=[];self.enabled=True;self.role='admin';self.failure=False
        def handle(request):
            self.calls.append(request.url.path)
            if self.failure:raise httpx.ConnectError('offline')
            if request.url.path=='/auth/feishu/start':return httpx.Response(200,json={
                'state':'s'*32,'url':'https://accounts.feishu.cn/open-apis/authen/v1/authorize?state='+('s'*32)})
            if request.url.path=='/auth/feishu/poll':return httpx.Response(200,json={
                'status':'ok','token':'verified-tv-token','user':{'role':'super_admin'}})
            if request.url.path=='/auth/me':
                if request.headers.get('authorization')!='Bearer verified-tv-token':return httpx.Response(401,json={})
                return httpx.Response(200,json={'id':12,'display_name':'测试成员','avatar':'','role':self.role,'enabled':self.enabled})
            return httpx.Response(200,json={'feishu_ready':True})
        self.identity=OAIdentity(transport=httpx.MockTransport(handle),now=lambda:self.clock[0])

    def test_login_checks_real_membership_and_consumes_local_state(self):
        start=self.identity.start();result=self.identity.poll(start['state'])
        self.assertEqual(result['user']['id'],12)
        self.assertEqual(result['user']['role'],'admin')
        self.assertEqual(result['token'],'verified-tv-token')
        with self.assertRaises(HTTPException):self.identity.poll(start['state'])

    def test_unknown_expired_and_cancelled_state_never_contacts_tv_poll(self):
        with self.assertRaises(HTTPException):self.identity.poll('unknown-state')
        start=self.identity.start();self.clock[0]+=301
        with self.assertRaises(HTTPException):self.identity.poll(start['state'])
        self.clock[0]=10;start=self.identity.start();self.identity.cancel(start['state'])
        with self.assertRaises(HTTPException):self.identity.poll(start['state'])
        self.assertNotIn('/auth/feishu/poll',self.calls)

    def test_member_revocation_and_permission_changes_are_revalidated(self):
        self.identity.member('verified-tv-token');self.enabled=False
        self.clock[0]+=16
        with self.assertRaises(HTTPException) as error:self.identity.member('verified-tv-token')
        self.assertEqual(error.exception.status_code,403)
        self.enabled=True;self.role='viewer'
        with self.assertRaises(HTTPException):self.identity.member('verified-tv-token')

    def test_auth_failure_and_network_failure_never_grant_access(self):
        with self.assertRaises(HTTPException):self.identity.member('local-admin-token')
        self.failure=True
        with self.assertRaises(HTTPException) as error:self.identity.member('verified-tv-token')
        self.assertEqual(error.exception.status_code,503)

    def test_cached_identity_is_bounded_and_logout_revokes_local_access(self):
        self.identity.member('verified-tv-token');self.identity.member('verified-tv-token')
        self.assertEqual(self.calls.count('/auth/me'),1)
        self.identity.logout('verified-tv-token')
        with self.assertRaises(HTTPException):self.identity.member('verified-tv-token')

    def test_http_identity_flow_and_logout_report_host_state(self):
        actions=[];app=FastAPI();app.include_router(create_router(self.identity,lambda *args:actions.append(args)))
        with TestClient(app) as client:
            self.assertEqual(client.get('/api/desktop/auth/status').json(),{'feishu_ready':True})
            start=client.post('/api/desktop/auth/start').json()
            result=client.get('/api/desktop/auth/poll',params={'state':start['state']})
            self.assertEqual(result.json()['user']['id'],12)
            headers={'Authorization':'Bearer '+result.json()['token']}
            self.assertEqual(client.get('/api/desktop/auth/me',headers=headers).json()['role'],'admin')
            self.assertEqual(actions[-1],('desktop-authenticated',{'authenticated':True}))
            pending=client.post('/api/desktop/auth/start').json()
            self.assertEqual(client.delete('/api/desktop/auth/pending',params={'state':pending['state']}).status_code,200)
            self.assertEqual(client.post('/api/desktop/auth/logout',headers=headers).status_code,200)
            self.assertEqual(actions[-1],('desktop-authenticated',{'authenticated':False}))
            self.assertEqual(client.get('/api/desktop/auth/me',headers=headers).status_code,401)

    def test_invalid_authority_response_cannot_open_an_external_url(self):
        def handle(request):return httpx.Response(200,json={'state':'s'*32,'url':'https://accounts.feishu.cn.evil.test/open-apis/authen/v1/authorize'})
        identity=OAIdentity(transport=httpx.MockTransport(handle))
        with self.assertRaises(HTTPException) as error:identity.start()
        self.assertEqual(error.exception.status_code,502)
        self.assertEqual(identity.pending,{})

    def test_missing_foreign_and_network_failures_do_not_revoke_the_current_desktop_session(self):
        with tempfile.TemporaryDirectory() as directory:
            session=OASession(Path(directory)/'session.json');session.save('verified-tv-token')
            actions=[];app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
            app.include_router(create_router(self.identity,lambda *args:actions.append(args),session))
            with TestClient(app) as client:
                for token in ('','other-token'):
                    self.assertEqual(client.get('/api/desktop/auth/me',headers={'Authorization':'Bearer '+token}).status_code,401)
                    self.assertEqual(actions,[])
                    self.assertEqual(session.load(),'verified-tv-token')
                self.failure=True
                self.assertEqual(client.get('/api/desktop/auth/me',headers={'Authorization':'Bearer verified-tv-token'}).status_code,503)
                self.assertEqual(actions,[]);self.assertEqual(session.load(),'verified-tv-token')
                self.failure=False;self.enabled=False
                self.assertEqual(client.get('/api/desktop/auth/me',headers={'Authorization':'Bearer verified-tv-token'}).status_code,403)
                self.assertEqual(actions,[('desktop-authenticated',{'authenticated':False})])
                self.assertEqual(session.load(),'')

    def test_unrelated_logout_request_cannot_clear_another_desktop_session(self):
        with tempfile.TemporaryDirectory() as directory:
            session=OASession(Path(directory)/'session.json');session.save('verified-tv-token')
            actions=[];app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
            app.include_router(create_router(self.identity,lambda *args:actions.append(args),session))
            with TestClient(app) as client:
                self.assertEqual(client.post('/api/desktop/auth/logout',headers={'Authorization':'Bearer other-token'}).status_code,401)
                self.assertEqual(session.load(),'verified-tv-token');self.assertEqual(actions,[])

    def test_pending_errors_and_invalid_authority_json_fail_closed(self):
        start=self.identity.start()
        self.identity.transport=httpx.MockTransport(lambda _:httpx.Response(200,json={'status':'pending'}))
        self.assertEqual(self.identity.poll(start['state']),{'status':'pending'})
        self.identity.transport=httpx.MockTransport(lambda _:httpx.Response(200,json={'status':'error'}))
        self.assertEqual(self.identity.poll(start['state'])['status'],'error')
        self.identity.transport=httpx.MockTransport(lambda _:httpx.Response(200,text='broken'))
        with self.assertRaises(HTTPException):self.identity.status()
        with self.assertRaises(HTTPException):self.identity.member('')


class SessionTest(unittest.TestCase):
    def test_late_failure_only_invalidates_the_matching_current_token(self):
        with tempfile.TemporaryDirectory() as directory:
            session=OASession(Path(directory)/'session.json');session.save('new-token')
            self.assertFalse(session.invalidate('old-token'))
            self.assertFalse(session.invalidate(''))
            self.assertEqual(session.load(),'new-token')
            self.assertTrue(session.invalidate('new-token'))
            self.assertEqual(session.load(),'')

    def test_verified_session_is_encrypted_persistent_and_removable(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'oa-session.json';session=OASession(path)
            self.assertEqual(session.load(),'')
            session.save('test-member-token')
            self.assertNotIn('test-member-token',path.read_text())
            self.assertEqual(OASession(path).load(),'test-member-token')
            session.clear();self.assertFalse(path.exists())
            path.write_text('{broken',encoding='utf-8');self.assertEqual(session.load(),'')
            path.write_text('{"token":"plain-token"}',encoding='utf-8');self.assertEqual(session.load(),'')


if __name__=='__main__':unittest.main()
