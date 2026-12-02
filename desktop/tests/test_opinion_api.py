"""Authenticated opinion workflows use only local records and isolated databases."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from desktop.media_api import create_router
from desktop.media_store import MediaStore
from desktop.prompt_api import create_router as prompt_router
from app.ai_prompts import PromptLibrary


class OpinionAPITest(unittest.TestCase):
    def test_recognition_filter_is_validated_and_applied_by_the_list_api(self):
        from desktop.tests.test_opinion import processor
        from desktop.opinion.service import OpinionService
        task=self.store.enqueue('weibo','保险',{'strict_entity':False});self.store.claim()
        self.store.ingest(task['id'],[{'platform_id':str(n),'content':f'保险理赔争议{n}。','source_url':f'https://example.org/{n}'} for n in (1,2)])
        row=self.store.posts('weibo')['items'][0]
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE');self.store.opinion.enqueue(db,row,'manual')
        OpinionService(self.store,processor).process_one()
        self.client.headers['Authorization']='Bearer member'
        for status in ('recognized','unrecognized'):
            response=self.client.get('/api/desktop/media/posts',params={'platform':'weibo','recognition':status,'page_size':1})
            self.assertEqual(response.status_code,200);self.assertEqual(response.json()['total'],1)
            self.assertEqual(response.json()['items'][0]['ai_analysis']['has_completed'],status=='recognized')
        self.assertEqual(self.client.get('/api/desktop/media/posts',params={'platform':'weibo','recognition':'invalid'}).status_code,422)
    def test_scope_preview_is_read_only_and_submission_uses_the_confirmed_ceiling(self):
        task=self.store.enqueue('weibo','保险',{'strict_entity':False});self.store.claim()
        self.store.ingest(task['id'],[{'platform_id':'1','content':'保险理赔争议','source_url':'https://example.org/1'}])
        self.client.headers['Authorization']='Bearer member';base='/api/desktop/media/analysis'
        preview=self.client.post(base+'/backfill/preview',json={'platform':'weibo','keyword':'保险'})
        self.assertEqual(preview.status_code,200)
        self.assertEqual(preview.json()['total'],1)
        self.assertFalse(self.store.opinion.summary()['batches'])
        self.store.ingest(task['id'],[{'platform_id':'2','content':'保险退保争议','source_url':'https://example.org/2'}])
        with patch('desktop.opinion.engine.model_ready',return_value=True):
            response=self.client.post(base+'/backfill',json={'platform':'weibo','keyword':'保险','max_id':preview.json()['max_id']})
        self.assertEqual(response.status_code,200);self.assertEqual(response.json()['total'],1)

    def test_concurrency_setting_is_authenticated_bounded_and_independent_of_the_auto_switch(self):
        base='/api/desktop/media/analysis/settings'
        self.assertEqual(self.client.put(base,json={'concurrency':3}).status_code,401)
        self.client.headers['Authorization']='Bearer member'
        response=self.client.put(base,json={'concurrency':3})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['concurrency'],3)
        self.assertIs(response.json()['auto_enabled'],False)
        self.assertEqual(self.client.put(base,json={'concurrency':5}).status_code,422)
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='offer-opinion-api-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.store=MediaStore(self.root/'media.sqlite3')
        def member(authorization:str=Header('')):
            if authorization!='Bearer member':raise HTTPException(401)
            return 'member'
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(member,lambda:self.store))
        app.include_router(prompt_router(member,lambda:PromptLibrary(self.root/'ai-prompts.json')))
        self.client=TestClient(app);self.addCleanup(self.client.close)

    def test_analysis_settings_are_authenticated_and_default_to_manual_only(self):
        path='/api/desktop/media/analysis/settings'
        self.assertEqual(self.client.get(path).status_code,401)
        self.client.headers['Authorization']='Bearer member'
        response=self.client.get(path)
        self.assertEqual(response.status_code,200)
        self.assertIs(response.json()['auto_enabled'],False)

    def test_prompt_library_exposes_the_insurance_industry_review_scene(self):
        self.client.headers['Authorization']='Bearer member'
        scenes=self.client.get('/api/desktop/ai-prompts').json()['scenes']
        self.assertEqual(scenes.get('insurance_opinion'),'保险行业舆情研判')

    def test_all_analysis_writes_require_oa_and_valid_parameters(self):
        base='/api/desktop/media/analysis'
        for method,path,body in [('PUT','/settings',{'auto_enabled':True}),('POST','/backfill',{}),('POST','/posts/1',{})]:
            self.assertEqual(self.client.request(method,base+path,json=body).status_code,401)
        self.client.headers['Authorization']='Bearer member'
        self.assertEqual(self.client.put(base+'/settings',json={'auto_enabled':'true'}).status_code,422)
        self.assertEqual(self.client.post(base+'/backfill',json={'platform':'unknown'}).status_code,422)
        with patch('desktop.opinion.engine.model_ready',return_value=False):
            self.assertEqual(self.client.put(base+'/settings',json={'auto_enabled':True}).status_code,409)
            self.assertEqual(self.client.post(base+'/backfill',json={}).status_code,409)

    def test_configure_backfill_and_manual_rejudge_use_the_saved_post_and_never_dispatch_browser_actions(self):
        from desktop.tests.test_opinion import processor
        from desktop.opinion.service import OpinionService
        task=self.store.enqueue('weibo','保险',{'strict_entity':False});self.store.claim()
        self.store.ingest(task['id'],[{'platform_id':'1','content':'保险理赔争议未解决。','source_url':'https://m.weibo.cn/detail/1'}])
        self.store.finish(task['id'],'done');row=self.store.posts('weibo')['items'][0]
        self.client.headers['Authorization']='Bearer member';base='/api/desktop/media/analysis'
        with patch('desktop.opinion.engine.model_ready',return_value=True):
            self.assertIs(self.client.put(base+'/settings',json={'auto_enabled':True}).json()['auto_enabled'],True)
            batch=self.client.post(base+'/backfill',json={'platform':'weibo','keyword':'保险','task_id':task['id']})
            self.assertEqual(batch.status_code,200);self.assertEqual(batch.json()['total'],1)
            self.assertEqual(self.client.post(base+'/posts/999',json={}).status_code,404)
            self.assertEqual(self.client.post(base+f"/posts/{row['id']}",json={'task_id':999}).status_code,404)
            response=self.client.post(base+f"/posts/{row['id']}",json={'task_id':task['id']})
            self.assertEqual(response.status_code,200);self.assertEqual(response.json()['ai_analysis']['status'],'pending')
        OpinionService(self.store,processor).process_one()
        detail=self.client.get(f"/api/desktop/media/posts/{row['id']}").json()
        self.assertEqual(detail['ai_analysis']['status'],'done')
        self.assertEqual(detail['ai_analysis']['result']['evidence'],['保险理赔争议未解决。'])
