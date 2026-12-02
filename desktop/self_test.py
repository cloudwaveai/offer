"""离线验证桌面后端与打包资源；不创建窗口、不连接 BOSS/OCR/飞书。"""
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch


def run():
    # The self-test is explicitly isolated; it must never reach a business MySQL.
    os.environ['OFFER_DATABASE_MODE']='sqlite'
    from desktop import state
    state.create_runtime()
    os.environ.update(state.worker_environment())
    from desktop.server import create_application
    from fastapi.testclient import TestClient
    from app.database import engine, SessionLocal
    from app import models
    from app.config import settings

    runtime = state.read_json(state.data_root() / "runtime.json")
    import httpx
    from desktop.oa_auth import OAIdentity
    def member_response(request):
        if request.url.path=='/auth/me' and request.headers.get('authorization')=='Bearer offline-member-token':
            return httpx.Response(200,json={'id':7,'display_name':'offline','enabled':True,'role':'admin','avatar':''})
        return httpx.Response(401,json={})
    auth_actions=[]
    application = create_application(oa_identity=OAIdentity(transport=httpx.MockTransport(member_response)),
        auth_dispatch=lambda *args:auth_actions.append(args), platform_dispatch=lambda *_args: {'items': [
            {'platform': key, 'available': True, 'login': {'state': 'unknown'}}
            for key in ('boss', 'douyin', 'weibo', 'toutiao', 'baidu')]})
    from app.database import init_db
    init_db()
    with SessionLocal() as database:
        legacy = [models.CollectTask(keyword="legacy-" + mode, mode=mode, target_node="desktop")
                  for mode in ("search", "company")]
        database.add_all(legacy)
        database.commit()
        legacy_ids = [task.id for task in legacy]
    with TestClient(application) as client:
        assert client.get("/api/health").status_code == 200
        for path in ("/docs", "/redoc", "/openapi.json"):
            # 未知无扩展路由可能返回 SPA；接口定义本身必须关闭。
            assert not client.get(path).headers.get("content-type", "").startswith("application/json") or client.get(path).status_code == 404
        assert application.docs_url is None and application.openapi_url is None
        with SessionLocal() as database:
            for task_id, role in zip(legacy_ids, state.WORKER_ROLES):
                task = database.get(models.CollectTask, task_id)
                assert task.target_node == state.worker_node_id(role)
                database.delete(task)
            database.commit()
        assert client.post("/api/desktop/session").status_code == 401
        session = client.post("/api/desktop/session", headers={"X-Desktop-Token": runtime["bootstrap_token"]})
        assert session.status_code == 200, session.text
        assert session.json()['token']=='' and session.json()['requires_oa']
        token = 'offline-member-token'
        headers = {"Authorization": "Bearer " + token}
        assert client.post("/api/desktop/session", headers={"X-Desktop-Token": runtime["bootstrap_token"]}).status_code == 401
        assert client.get("/api/desktop/settings").status_code == 401
        from app.auth import create_token
        assert client.get('/api/desktop/settings',headers={'Authorization':'Bearer '+create_token('admin')}).status_code==401
        assert client.get("/api/desktop/settings", headers=headers).status_code == 200
        from desktop.oa_session import OASession
        OASession(state.data_root()/'oa-session.json').save(token)
        assert client.get('/api/desktop/auth/me',headers=headers).status_code==200
        auth_actions.clear()
        assert client.get('/api/desktop/settings').status_code==401
        assert client.get('/api/desktop/settings',headers={'Authorization':'Bearer unrelated-token'}).status_code==401
        assert auth_actions==[], 'Unrelated requests must not revoke the logged-in desktop'
        initial_settings=client.get('/api/desktop/settings',headers=headers).json()['values']
        for key in ('deepseek_base_url','deepseek_model','deepseek_max_tokens','deepseek_timeout_seconds'):
            assert initial_settings[key]=='', initial_settings
        assert client.get('/api/desktop/ai-prompts').status_code == 401
        prompt_body={'name':'简历','scene':'resume_summary','content':'保留岗位和时间'}
        prompt=client.post('/api/desktop/ai-prompts',headers=headers,json=prompt_body).json()
        bound=client.put('/api/desktop/ai-prompts/bindings/resume_summary',headers=headers,json={'prompt_id':prompt['id']})
        assert bound.status_code==200, bound.text
        assert state.read_json(state.data_root()/'ai-prompts.json')['bindings']['resume_summary']==prompt['id']
        assert client.post('/api/collect/tasks', headers=headers, json={'mode':'ocr'}).status_code == 400
        # Four source adapters, local persistence, task queue, analysis and export are bundled.
        from desktop.media_store import MediaStore
        from desktop.media_parsers import parse_response
        sources = client.get('/api/desktop/media/sources', headers=headers)
        assert sources.status_code == 200 and len(sources.json()['items']) == 4
        assert all('worker_online' not in item and item['available'] for item in sources.json()['items'])
        assert client.get('/api/desktop/platforms').status_code == 401
        assert len(client.get('/api/desktop/platforms',headers=headers).json()['items']) == 5
        assert client.get('/api/desktop/media/sources').status_code == 401
        media_task = client.post('/api/desktop/media/tasks', headers=headers,
                                 json={'platform':'weibo','keyword':'offline-media'})
        assert media_task.status_code == 200, media_task.text
        media_store = MediaStore()
        media_claimed = media_store.claim()
        assert media_claimed['id'] == media_task.json()['id']
        fixture = {'data': {'cards': [{'mblog': {'id':'offline-media','text':'offline-media 投诉',
                                                'user':{'screen_name':'offline'}}}]}}
        media_store.ingest(media_claimed['id'], parse_response('weibo', fixture))
        media_store.finish(media_claimed['id'],'done','target_reached')
        records = client.get('/api/desktop/media/posts', headers=headers, params={'platform':'weibo'}).json()
        assert records['total'] == 1 and 'sentiment' not in records['items'][0]
        assert 'data' not in records['items'][0]
        detail = client.get(f"/api/desktop/media/posts/{records['items'][0]['id']}", headers=headers)
        assert detail.json()['content'] == 'offline-media 投诉'
        exported = client.get('/api/desktop/media/export',headers=headers,params={'platform':'weibo'})
        assert exported.status_code == 200 and 'offline-media' in exported.text
        from desktop.platforms import PLATFORMS
        from desktop.media_native_baidu import source_records
        assert all(platform['engine'] == 'electron-native' for platform in PLATFORMS.values())
        assert runtime['browser_transport'] == 'electron-native' and not runtime['platform_ports']
        assert runtime['recruit_port'] is None and runtime['company_port'] is None
        baidu_records = source_records([{'title':'offline-baidu','snippet':'search snippet',
                                         'source_url':'https://example.com/offline'}], 'offline-baidu', 0)
        assert len(baidu_records) == 1 and baidu_records[0]['content_scope'] == 'search_snippet'
        saved = client.post("/api/desktop/settings", json={"values": {
            "ocr_service_url": "http://127.0.0.1:8085", "deepseek_api_key": "test-secret",
        }}, headers=headers)
        assert saved.status_code == 200, saved.text
        masked = client.get("/api/desktop/settings", headers=headers).json()
        assert masked["values"]["deepseek_api_key"] == ""
        assert masked["configured"]["deepseek_api_key"]
        invalid = client.post("/api/desktop/settings", json={"values": {"ocr_service_url": "invalid"}}, headers=headers)
        assert invalid.status_code == 400
        before = state.load_settings()
        changed = client.post('/api/desktop/settings', headers=headers, json={'values': {
            'ai_api_format':'anthropic', 'deepseek_model':'configured-model', 'deepseek_api_key':'',
            'deepseek_max_tokens':'4096','deepseek_timeout_seconds':'90','deepseek_base_url':'https://gateway.example/v1'}})
        assert changed.status_code == 200, changed.text
        after = state.load_settings()
        assert after['deepseek_api_key'] == before['deepseek_api_key']
        assert after['field_enc_key'] == before['field_enc_key']
        assert after['ocr_service_url'] == before['ocr_service_url']
        assert after['ai_api_format'] == settings.ai_api_format == 'anthropic'
        assert settings.deepseek_max_tokens == 4096 and settings.deepseek_timeout_seconds == 90
        for field,value in [('ai_api_format','invalid'),('deepseek_max_tokens','0'),
                            ('deepseek_timeout_seconds','-1'),('deepseek_base_url','https://key@invalid.example')]:
            rejected = client.post('/api/desktop/settings', headers=headers, json={'values':{field:value}})
            assert rejected.status_code == 400, rejected.text
            assert state.load_settings() == after
        client.post('/api/desktop/settings',headers=headers,json={'values':{'ai_api_format':'openai'}})
        with patch("desktop.server.dispatch_action") as dispatch:
            assert client.post("/api/desktop/action/login-recruit", headers=headers).status_code == 200
            dispatch.assert_called_once_with("login-recruit")
        with patch("desktop.server.dispatch_action", side_effect=KeyError("OFFER_CONTROL_PORT")):
            assert client.post("/api/desktop/action/open-data", headers=headers).status_code == 503
        assert not (state.data_root() / "command.json").exists()
        page = client.get("/boss/data")
        assert page.status_code == 200 and "window.__offerDesktop=true" in page.text
        assert client.get("/api/unknown").status_code == 404
        # 实际任务链：界面创建任务 -> 软件注册采集身份 -> 领取 -> 完成。
        task = client.post("/api/collect/tasks", headers=headers, json={"keyword": "Python", "mode": "search"})
        assert task.status_code == 200, task.text
        task_id = task.json()["id"]
        role_headers = {}
        for role in state.WORKER_ROLES:
            node_id = state.worker_node_id(role)
            role_headers[role] = {"X-Ingest-Key": settings.ingest_key, "X-Node-Id": node_id,
                                  "X-Node-Caps": role}
            heartbeat = client.post("/api/collect/heartbeat", headers=role_headers[role],
                                    json={"node_id": node_id, "hostname": "desktop", "caps": role})
            assert heartbeat.status_code == 200, heartbeat.text
        for role in ("company",):
            assert client.get("/api/collect/tasks/next", headers=role_headers[role]).json()["task"] is None
        ingest_headers = role_headers["recruit"]
        claimed = client.get("/api/collect/tasks/next", headers=ingest_headers)
        assert claimed.status_code == 200 and claimed.json()["task"]["id"] == task_id, claimed.text
        completed = client.post(f"/api/collect/tasks/{task_id}/result", headers=ingest_headers,
                                json={"success": True, "message": "offline check", "ingested": 0, "node_id": state.worker_node_id("recruit")})
        assert completed.status_code == 200, completed.text
        # Real PDF upload -> queued summary -> shared AI transport -> persisted structured result.
        from app import summary_queue
        with SessionLocal() as database:
            person = models.Person(open_id="offline-pdf", name="offline-pdf", resume_status="none")
            database.add(person); database.commit(); person_id = person.id
        pdf = (b'%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n'
               b'2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n'
               b'3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << >> >> endobj\n'
               b'trailer << /Root 1 0 R >>\n%%EOF')
        uploaded = client.post(f"/api/resume/persons/{person_id}/upload", headers=headers,
                               files={"file": ("resume.pdf", pdf, "application/pdf")})
        assert uploaded.status_code == 200 and uploaded.json()['success'], uploaded.text
        original_client = httpx.Client
        requests = []
        def ai_response(request):
            requests.append(request)
            assert request.url.path == '/v1/chat/completions'
            data = json.loads(request.content)
            assert '保留岗位和时间' in data['messages'][0]['content']
            part = data['messages'][1]['content'][0]
            assert part['type'] == 'file' and part['file']['file_data'].startswith('data:application/pdf;base64,')
            return httpx.Response(200, json={'choices':[{'finish_reason':'stop','message':{
                'content':json.dumps({'name':'offline','sections':[{'title':'技能','items':['offline result']}]})}}]})
        with patch('app.ai_client.httpx.Client', side_effect=lambda **kwargs:
                original_client(transport=httpx.MockTransport(ai_response), **kwargs)):
            queued = client.post(f"/api/resume/persons/{person_id}/summarize", headers=headers)
            assert queued.status_code == 200 and queued.json()['success'], queued.text
            summary_queue._get_manager().join()
        assert len(requests) == 1
        with SessionLocal() as database:
            restored = database.get(models.Person, person_id)
            assert restored.resume_summary_status == 'ok', restored.resume_summary_status
            assert json.loads(restored.resume_summary)['name'] == 'offline'
            assert restored.resume_status == 'uploaded' and not restored.resume_text
            assert not database.query(models.CollectTask).filter(models.CollectTask.mode == 'ocr').count()
    with engine.connect() as connection:
        from sqlalchemy import text
        assert connection.execute(text("PRAGMA integrity_check")).scalar() == "ok"
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
    # 实际旧表升级：补字段且保留原行，并回填标量默认值。
    from sqlalchemy import Table, Column, Integer
    from app.database import Base, init_db
    upgrade = Table("_desktop_upgrade_check", Base.metadata,
                    Column("id", Integer, primary_key=True), Column("added_count", Integer, default=7))
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE _desktop_upgrade_check (id INTEGER PRIMARY KEY)"))
        connection.execute(text("INSERT INTO _desktop_upgrade_check (id) VALUES (1)"))
    init_db()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT added_count FROM _desktop_upgrade_check WHERE id=1")).scalar() == 7
    upgrade.drop(engine)
    Base.metadata.remove(upgrade)
    print(json.dumps({"ok": True, "database": "sqlite", "task_flow": "passed", "media_flow": "passed", "ui_assets": "passed"}))
