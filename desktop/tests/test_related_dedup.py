"""Related terms aggregate appearances without destroying source snapshots."""
import csv
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'backend'),str(Path(__file__).resolve().parents[2]/'collector')]
from desktop.media_store import MediaStore
from desktop.media_api import create_router
from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient


class RelatedDedupTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(prefix='offer-related-dedup-');self.addCleanup(folder.cleanup)
        self.store=MediaStore(Path(folder.name)/'media.sqlite3')

    def collect(self,keyword,moment,pages):
        task=self.store.enqueue('baidu',keyword,{});self.store.claim()
        for offset,sections in pages:
            values=[dict(term='保险客服',url='https://www.baidu.com/s?'+urlencode({'wd':'保险客服'}),
                section=section,region='right' if section=='related_search' else 'inline',position=1) for section in sections]
            with patch('desktop.media_related.time.time',return_value=moment+offset):
                self.store.related.ingest_page(task['id'],dict(page=offset,url='https://www.baidu.com/s?'+urlencode({'wd':keyword,'pn':offset}),related_searches=values),[])
        self.store.finish(task['id'],'done');return task['id']

    def fixture(self):
        first=self.collect('环平保险',100,[(0,['related_search']),(10,['related_search','people_also_search'])])
        last=self.collect('环平保险',300,[(0,['related_search'])])
        return first,last

    def test_cross_page_task_and_module_occurrences_merge_with_correct_counts_and_history(self):
        first,last=self.fixture();result=self.store.related.list()
        self.assertEqual(result['total'],1)
        self.assertEqual(result['occurrences_total'],4)
        item=result['items'][0]
        self.assertEqual((item['seen_count'],item['task_count'],item['first_seen'],item['last_seen']),(4,2,100,300))
        self.assertEqual(set(item['sections']),{'related_search','people_also_search'})
        self.assertEqual(set(item['regions']),{'right','inline'})
        history=self.store.related.occurrences('环平保险','保险客服',page=1,page_size=2)
        self.assertEqual(history['total'],4);self.assertEqual(len(history['items']),2)
        self.assertEqual(history['items'][0]['task_id'],last)
        self.assertEqual(self.store.related.list(first)['items'][0]['seen_count'],3)
        with self.store.connect() as db:self.assertEqual(len(list(self.store.related.rows(db))),4)
        self.assertEqual(self.store.related.list(deduplicate=False)['total'],4)

    def test_search_contexts_stay_separate_and_unique_paging_and_filters_agree(self):
        self.fixture();self.collect('另一家公司',400,[(0,['related_search'])])
        result=self.store.related.list(page=999,page_size=1)
        self.assertEqual((result['total'],result['page'],len(result['items'])),(2,2,1))
        filtered=self.store.related.list(q='环平')
        self.assertEqual(filtered['total'],1);self.assertEqual(filtered['items'][0]['seen_count'],4)
        self.assertEqual(self.store.related.occurrences('环平保险',"' OR 1=1 --")['total'],0)
        self.assertEqual(self.store.related.occurrences('不存在','保险客服')['total'],0)

    def test_api_export_and_history_use_same_grouping_and_require_authorization(self):
        first,last=self.fixture()
        def user(authorization:str=Header('')):
            if authorization!='Bearer test':raise HTTPException(401)
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(user,lambda:self.store))
        with TestClient(app) as client:
            path='/api/desktop/media/related-searches'
            self.assertEqual(client.get(path+'/occurrences',params={'keyword':'环平保险','term':'保险客服'}).status_code,401)
            client.headers['Authorization']='Bearer test'
            self.assertEqual(client.get(path).json()['total'],1)
            self.assertEqual(client.get(path,params={'deduplicate':False}).json()['total'],4)
            rows=list(csv.DictReader(io.StringIO(client.get(path+'/export').content.decode('utf-8-sig'))))
            self.assertEqual(len(rows),1);self.assertEqual(rows[0]['出现次数'],'4')
            self.assertEqual(rows[0]['涉及任务数'],'2');self.assertIn('大家还在搜',rows[0]['模块'])
            params={'keyword':'环平保险','term':'保险客服','task_id':first,'page_size':2,'page':2}
            history=client.get(path+'/occurrences',params=params).json()
            self.assertEqual((history['total'],history['page'],len(history['items'])),(3,2,1))
            self.assertEqual(client.get(path+'/occurrences',params={'keyword':'','term':'保险客服'}).status_code,422)


class MySQLRelatedDedupTest(RelatedDedupTest):
    def setUp(self):
        from desktop.tests.mysql_fixture import databases
        self.store=MediaStore(mysql_config=databases(self))


if __name__=='__main__':unittest.main()
