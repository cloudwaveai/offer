"""Page metadata stays independent of post limits and survives later stops."""
from pathlib import Path
import asyncio
import csv
import io
import sqlite3
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'collector')]
from desktop.media_store import MediaStore
from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient
from desktop.media_api import create_router


class BaiduRelatedTest(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory(prefix='offer-related-')
        self.addCleanup(self.folder.cleanup)
        self.store=MediaStore(Path(self.folder.name)/'media.sqlite3')
        self.task=self.store.enqueue('baidu','环平保险',{'strict_entity':False});self.store.claim()

    def page(self,offset=0):
        return {'state':'ready','page':offset,'url':f'https://www.baidu.com/s?wd=环平保险&pn={offset}',
            'related_searches':[dict(term='环平保险客服热线',url='https://www.baidu.com/s?wd=环平保险客服热线',region='right',position=1)]}

    def test_page_snapshot_is_durable_and_does_not_count_as_posts(self):
        with tempfile.TemporaryDirectory(prefix='offer-related-') as folder:
            path=Path(folder)/'media.sqlite3'
            store=MediaStore(path)
            task=store.enqueue('baidu','环平保险',{});store.claim()
            page={'page':0,'url':'https://www.baidu.com/s?wd=环平保险','related_searches':[
                {'term':'环平保险客服热线','url':'https://www.baidu.com/s?wd=环平保险客服热线','region':'right','position':1}]}
            self.assertTrue(hasattr(store,'related'),'Page snapshots must be owned by the durable store')
            store.related.ingest_page(task['id'],page,[])
            store.related.ingest_page(task['id'],page,[])
            reopened=MediaStore(path)
            result=reopened.related.list(task_id=task['id'])
            self.assertEqual(result['total'],1)
            self.assertEqual(result['items'][0]['term'],'环平保险客服热线')
            self.assertEqual(result['items'][0]['keyword'],'环平保险')
            self.assertEqual(result['items'][0]['position'],1)
            self.assertEqual(reopened.get_task(task['id'])['collected'],0)

    def test_empty_page_snapshot_is_distinguishable_from_history_without_metadata(self):
        self.assertEqual(self.store.related.list(task_id=self.task['id'])['pages_captured'],0)
        page=self.page();page['related_searches']=[]
        self.store.related.ingest_page(self.task['id'],page,[])
        self.assertEqual(self.store.related.list(task_id=self.task['id'])['pages_captured'],1)
        self.assertEqual(self.store.related.list(task_id=self.task['id'])['total'],0)
        self.assertEqual(self.store.posts('baidu')['total'],0)

    def test_people_also_search_keeps_section_and_separate_duplicate_terms(self):
        page=self.page()
        page['related_searches'] += [dict(term='环平保险客服热线',url='https://www.baidu.com/s?wd=环平保险客服热线',
            section='people_also_search',region='inline',position=1)]
        self.store.related.ingest_page(self.task['id'],page,[])
        result=self.store.related.list(task_id=self.task['id'],deduplicate=False)
        self.assertEqual(result['total'],2)
        self.assertEqual({row['section'] for row in result['items']},{'related_search','people_also_search'})
        merged=self.store.related.list(task_id=self.task['id'])
        self.assertEqual(merged['total'],1)
        self.assertEqual(merged['items'][0]['seen_count'],2)
        self.assertEqual(set(merged['items'][0]['sections']),{'related_search','people_also_search'})
        self.assertEqual(self.store.get_task(self.task['id'])['collected'],0)

    def test_module_labels_reach_api_export_and_legacy_snapshots_keep_their_meaning(self):
        def user():return 'test'
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(user,lambda:self.store))
        page=self.page();page['related_searches'][0].update(section='people_also_search',region='inline')
        self.store.related.ingest_page(self.task['id'],page,[])
        with TestClient(app) as client:
            path='/api/desktop/media/related-searches'
            item=client.get(path).json()['items'][0]
            self.assertEqual(item['section'],'people_also_search')
            self.assertEqual(item['region'],'inline')
            rows=list(csv.reader(io.StringIO(client.get(path+'/export',params={'deduplicate':False}).content.decode('utf-8-sig'))))
            self.assertEqual(rows[0][-1],'模块')
            self.assertEqual(rows[1][-1],'大家还在搜')
            self.assertEqual(rows[1][3],'结果区')
            # A pre-extension JSON snapshot has no section field.
            import json
            legacy=self.page()['related_searches']
            with self.store.connect() as db:
                db.execute('UPDATE baidu_search_pages SET related_json=?',(json.dumps(legacy),))
            self.assertEqual(client.get(path).json()['items'][0]['section'],'related_search')
            rows=list(csv.reader(io.StringIO(client.get(path+'/export',params={'deduplicate':False}).content.decode('utf-8-sig'))))
            self.assertEqual(rows[1][-1],'相关搜索')

    def test_invalid_page_identity_and_external_links_do_not_write(self):
        for mutate in (lambda p:p.update(url='https://www.baidu.com/s?wd=其他'),
                       lambda p:p.update(page=10),
                       lambda p:p['related_searches'][0].update(url='https://evil.example/s?wd=环平保险客服热线'),
                       lambda p:p['related_searches'][0].update(position=2)):
            page=self.page();mutate(page)
            with self.assertRaises(ValueError): self.store.related.ingest_page(self.task['id'],page,[])
        self.assertEqual(self.store.related.list()['pages_captured'],0)

    def test_page_metadata_failure_rolls_back_post_writes_in_the_same_transaction(self):
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_page BEFORE INSERT ON baidu_search_pages BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.related.ingest_page(self.task['id'],self.page(),[dict(platform_id='1',content='环平保险正文摘要',source_url='https://example.com/1')])
        self.assertEqual(self.store.posts('baidu')['total'],0)
        self.assertEqual(self.store.get_task(self.task['id'])['collected'],0)

    def test_later_verification_retains_first_page_related_terms_and_original_posts(self):
        import json
        with self.store.connect() as db:
            db.execute('UPDATE tasks SET options=? WHERE id=?',(json.dumps({**self.task['options'],'max_pages':2}),self.task['id']))
        self.task=self.store.get_task(self.task['id'])
        from desktop.media_native_baidu import collect_baidu
        from desktop.media_collector import MediaRisk
        from unittest.mock import patch
        from types import SimpleNamespace
        clock=[0]
        async def sleep(seconds):clock[0]+=seconds
        first=self.page();first.update(rows=[dict(title='环平保险',snippet='原有摘要',source_url='https://example.com/1')],
                                     next_url='https://www.baidu.com/s?wd=环平保险&pn=10')
        class Session:
            step=0
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def call(self,action):
                if action=='read': return first if self.step==0 else {'state':'risk','message':'验证'}
                self.step=1;return {'state':'loading'}
        async def run():
            with self.assertRaises(MediaRisk):
                await collect_baidu(self.task,lambda _:self.fail('atomic page callback must own post writes'),lambda _:True,
                    lambda _:Session(),on_page=lambda page,rows:self.store.related.ingest_page(self.task['id'],page,rows))
        with patch('desktop.media_native_baidu.time',SimpleNamespace(monotonic=lambda:clock[0])),patch('desktop.media_native_baidu.asyncio.sleep',sleep):
            asyncio.run(run())
        self.assertEqual(self.store.related.list()['total'],1)
        self.assertEqual(self.store.posts('baidu')['total'],1)

    def test_api_and_csv_have_oa_permissions_task_filters_and_formula_protection(self):
        def user(authorization:str=Header('')):
            if authorization!='Bearer test':raise HTTPException(401)
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(user,lambda:self.store))
        page=self.page();page['related_searches'].append(dict(term='=formula',url='https://www.baidu.com/s?wd=%3Dformula',region='bottom',position=1))
        self.store.related.ingest_page(self.task['id'],page,[])
        with TestClient(app) as client:
            path='/api/desktop/media/related-searches'
            self.assertEqual(client.get(path).status_code,401)
            client.headers['Authorization']='Bearer test'
            response=client.get(path,params={'task_id':self.task['id'],'page_size':1})
            self.assertEqual(response.json()['total'],2)
            self.assertEqual(len(response.json()['items']),1)
            self.assertEqual(response.json()['items'][0]['region'],'right')
            self.assertEqual(client.get(path,params={'q':'客服'}).json()['total'],1)
            self.assertEqual(client.get(path,params={'task_id':999}).json()['total'],0)
            exported=client.get(path+'/export',params={'task_id':self.task['id'],'deduplicate':False})
            rows=list(csv.reader(io.StringIO(exported.content.decode('utf-8-sig'))))
            self.assertEqual(rows[1][5],'环平保险客服热线')
            self.assertEqual(rows[2][5],"'=formula")
            summary=list(csv.DictReader(io.StringIO(client.get(path+'/export',params={'q':'=formula'}).content.decode('utf-8-sig'))))
            self.assertEqual(len(summary),1)
            self.assertEqual(summary[0]['相关搜索'],"'=formula")
            self.assertEqual(summary[0]['出现次数'],'1')
            self.assertEqual(self.store.get_task(self.task['id'])['collected'],0)


if __name__=='__main__': unittest.main()
