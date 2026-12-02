"""Source-keyword membership comes from tasks, with isolated SQLite/MySQL fixtures."""
import csv
import io
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode
from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient
from desktop.media_api import create_router
from desktop.media_store import MediaStore

class MediaKeywordTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.store=MediaStore(Path(folder.name)/'media.sqlite3')

    def collect(self,keyword,platform='weibo',ids=('shared',),version='旧摘要'):
        task=self.store.enqueue(platform,keyword,{'strict_entity':False});self.store.claim()
        rows=[{'platform_id':pid,'title':pid,'content':platform+' '+version+' '+pid,
            'source_url':'https://example.com/'+platform+'/'+pid,'search_keyword':keyword} for pid in ids]
        if platform=='baidu':
            self.store.related.ingest_page(task['id'],{'page':0,'url':'https://www.baidu.com/s?'+urlencode({'wd':keyword}),
                'related_searches':[{'term':'共同相关词','url':'https://www.baidu.com/s?'+urlencode({'wd':'共同相关词'}),
                                    'region':'right','position':1}]},rows)
        else:self.store.ingest(task['id'],rows)
        self.store.finish(task['id'],'done');return task['id']

    def client(self):
        def user(authorization:str=Header('')):
            if authorization!='Bearer test':raise HTTPException(401)
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(user,lambda:self.store));client=TestClient(app);self.addCleanup(client.close)
        return client

    def test_keyword_membership_survives_later_collection_without_duplicate_rows_or_platform_leaks(self):
        client=self.client();client.headers['Authorization']='Bearer test'
        for platform in ('weibo','douyin','toutiao','baidu'):
            first=self.collect('环平保险',platform,('shared','only-first'))
            self.collect('叮咚保险',platform,('shared','only-second'),'新摘要')
            params={'platform':platform,'keyword':'环平保险'}
            result=client.get('/api/desktop/media/posts',params=params).json()
            self.assertEqual(result['total'],2)
            self.assertEqual({row['title'] for row in result['items']},{'shared','only-first'})
            self.assertEqual(client.get('/api/desktop/media/posts',params={**params,'keyword':'叮咚保险'}).json()['total'],2)
            self.assertEqual(client.get('/api/desktop/media/posts',params={**params,'keyword':''}).json()['total'],3)
            self.assertEqual(client.get('/api/desktop/media/posts',params={**params,'keyword':'环平'}).json()['total'],0)
            self.assertEqual(client.get('/api/desktop/media/posts',params={**params,'q':'only-first'}).json()['total'],1)
            self.assertEqual(client.get('/api/desktop/media/posts',params={**params,'task_id':first,'keyword':'叮咚保险'}).json()['total'],0)

    def test_task_keyword_filter_preserves_baidu_history_and_csv_uses_the_same_membership(self):
        first=self.collect('环平保险','baidu',('shared','only-first'))
        self.collect('叮咚保险','baidu',('shared','only-second'),'新摘要')
        client=self.client();client.headers['Authorization']='Bearer test'
        params={'platform':'baidu','keyword':'环平保险','task_id':first}
        results=client.get('/api/desktop/media/posts',params=params).json()['items']
        self.assertIn('旧摘要',next(row['content'] for row in results if row['title']=='shared'))
        exported=client.get('/api/desktop/media/export',params=params)
        rows=list(csv.DictReader(io.StringIO(exported.content.decode('utf-8-sig'))))
        self.assertEqual(len(rows),2);self.assertTrue(all('旧摘要' in row['内容'] for row in rows))
        empty=client.get('/api/desktop/media/export',params={**params,'keyword':'叮咚保险'})
        self.assertEqual(len(list(csv.DictReader(io.StringIO(empty.content.decode('utf-8-sig'))))),0)
        global_export=client.get('/api/desktop/media/export',params={'platform':'baidu','keyword':'环平保险'})
        self.assertEqual(len(list(csv.DictReader(io.StringIO(global_export.content.decode('utf-8-sig'))))),2)

    def test_keyword_options_are_authenticated_bounded_deduplicated_and_search_literal_characters(self):
        self.collect('环平保险');self.collect('叮咚保险');self.collect('环平保险');self.collect('_%',ids=('literal-only',))
        self.collect('其他平台','douyin');self.store.enqueue('weibo','还没有结果',{})
        client=self.client();path='/api/desktop/media/keywords'
        self.assertEqual(client.get(path,params={'platform':'weibo'}).status_code,401)
        client.headers['Authorization']='Bearer test'
        result=client.get(path,params={'platform':'weibo','page_size':2}).json()
        self.assertEqual(result['total'],3);self.assertEqual([row['keyword'] for row in result['items']],['_%','环平保险'])
        self.assertEqual(client.get(path,params={'platform':'weibo','page':2,'page_size':2}).json()['items'],[{'keyword':'叮咚保险'}])
        self.assertEqual(client.get(path,params={'platform':'weibo','q':'%'}).json()['items'],[{'keyword':'_%'}])
        literal=client.get('/api/desktop/media/posts',params={'platform':'weibo','keyword':'_%'}).json()
        self.assertEqual([row['title'] for row in literal['items']],['literal-only'])
        self.assertEqual(client.get('/api/desktop/media/posts',params={'platform':'weibo','keyword':'%'}).json()['total'],0)
        self.assertEqual(client.get(path,params={'platform':'weibo','page_size':101}).status_code,422)
        self.assertEqual(client.get('/api/desktop/media/posts',params={'platform':'weibo','keyword':"' OR 1=1 --"}).json()['total'],0)

    def test_related_terms_counts_pages_and_export_follow_the_exact_collection_keyword(self):
        self.collect('环平保险','baidu');self.collect('叮咚保险','baidu')
        client=self.client();client.headers['Authorization']='Bearer test';path='/api/desktop/media/related-searches'
        params={'keyword':'环平保险'}
        result=client.get(path,params=params).json()
        self.assertEqual((result['total'],result['pages_captured'],result['occurrences_total']),(1,1,1))
        self.assertEqual(result['items'][0]['keyword'],'环平保险')
        self.assertEqual(client.get(path,params={**params,'deduplicate':False}).json()['total'],1)
        exported=client.get(path+'/export',params=params)
        rows=list(csv.DictReader(io.StringIO(exported.content.decode('utf-8-sig'))))
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['搜索词'],'环平保险')

class MySQLMediaKeywordTest(MediaKeywordTest):
    def setUp(self):
        from desktop.tests.mysql_fixture import databases
        self.store=MediaStore(mysql_config=databases(self))
