import hashlib
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from desktop.media_api import create_router
from desktop.media_store import MediaStore

BYTES=b'local raster fixture'
ASSET=hashlib.sha256(BYTES).hexdigest()+'.png'
SECOND=hashlib.sha256(b'other local raster').hexdigest()+'.png'


class InlineImageTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.store=MediaStore(self.root/'media.sqlite3')

    def task(self,platform='baidu'):
        task=self.store.enqueue(platform,'关键词',{'strict_entity':False});self.store.claim();return task

    def page(self,task,asset,status='saved'):
        snapshot={'page':0,'url':'https://www.baidu.com/s?wd=关键词','related_searches':[]}
        row={'platform_id':'same','title':'标题','content':'搜索摘要','source_url':'https://example.com/article',
             'search_offset':0,'search_rank':1,'media':[{'kind':'image','order':0,'urls':['https://img.example/a.png'],
                'status':status,**({'asset_id':asset,'mime':'image/png'} if status=='saved' else {})}]}
        self.store.related.ingest_page(task['id'],snapshot,[row])

    def test_weibo_and_baidu_summary_lists_include_media_without_requesting_individual_post_bodies(self):
        weibo=self.task('weibo');self.store.ingest(weibo['id'],[{'platform_id':'weibo','content':'原文',
            'source_url':'https://m.weibo.cn/detail/1','media':[{'kind':'video_preview','status':'saved','asset_id':ASSET}]}])
        self.store.finish(weibo['id'],'done')
        row=self.store.posts('weibo',summary=True)['items'][0]
        self.assertNotIn('data',row)
        self.assertEqual(row['media'][0]['asset_id'],ASSET)
        task=self.task();self.page(task,ASSET)
        for task_id in (None,task['id']):
            row=self.store.posts('baidu',task_id=task_id,summary=True)['items'][0]
            self.assertNotIn('data',row)
            self.assertEqual(row['media'][0]['asset_id'],ASSET)

    def test_late_media_updates_the_running_occurrence_but_not_finished_task_history(self):
        first=self.task();self.page(first,None,'not_received');self.page(first,ASSET);self.store.finish(first['id'],'done')
        self.assertEqual(self.store.posts('baidu',task_id=first['id'],summary=True)['items'][0]['media'][0]['asset_id'],ASSET)
        second=self.task();self.page(second,SECOND);self.store.finish(second['id'],'done')
        self.assertEqual(self.store.posts('baidu',task_id=first['id'],summary=True)['items'][0]['media'][0]['asset_id'],ASSET)
        self.assertEqual(self.store.posts('baidu',task_id=second['id'],summary=True)['items'][0]['media'][0]['asset_id'],SECOND)

    def test_image_endpoint_reads_the_selected_task_snapshot_and_refuses_other_task_images(self):
        first=self.task();self.page(first,ASSET);self.store.finish(first['id'],'done')
        second=self.task();self.page(second,SECOND);self.store.finish(second['id'],'done')
        post_id=self.store.posts('baidu')['items'][0]['id']
        folder=self.root/'media-assets';folder.mkdir();(folder/ASSET).write_bytes(BYTES);(folder/SECOND).write_bytes(b'other local raster')
        def user(authorization:str=Header('')):
            if authorization!='Bearer test':raise HTTPException(401)
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None);app.include_router(create_router(user,lambda:self.store))
        with patch('desktop.media_assets.state.data_root',return_value=self.root),TestClient(app) as client:
            path=f'/api/desktop/media/posts/{post_id}/assets/{ASSET}'
            self.assertEqual(client.get(path,params={'task_id':first['id']}).status_code,401)
            client.headers['Authorization']='Bearer test'
            self.assertEqual(client.get(path,params={'task_id':first['id']}).content,BYTES)
            self.assertEqual(client.get(path,params={'task_id':second['id']}).status_code,404)
            self.assertEqual(client.get(path,params={'task_id':999}).status_code,404)


class MySQLInlineImageTest(InlineImageTest):
    def setUp(self):
        from desktop.tests.mysql_fixture import databases
        config=databases(self)
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.store=MediaStore(self.root/'unused.sqlite3',mysql_config=config)
