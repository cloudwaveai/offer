"""Task-owned result snapshots and local archives; disposable databases only."""
import json
import asyncio
import csv
import io
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'backend'),str(ROOT/'collector')]
from desktop.media_store import MediaStore
from desktop.media_api import create_router


class BaiduResultsTest(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory(prefix='offer-results-')
        self.addCleanup(self.folder.cleanup)
        self.root=Path(self.folder.name)
        self.store=MediaStore(self.root/'media.sqlite3')

    def task(self):
        task=self.store.enqueue('baidu','环平保险',{'strict_entity':False})
        self.store.claim()
        return task

    def page(self,task,content):
        snapshot={'page':0,'url':'https://www.baidu.com/s?wd=环平保险','related_searches':[
            dict(term='环平保险客服热线',url='https://www.baidu.com/s?wd=环平保险客服热线',region='right',position=1),
            dict(term='环平保险我的保单',url='https://www.baidu.com/s?wd=环平保险我的保单',region='inline',section='people_also_search',position=1)]}
        self.store.related.ingest_page(task['id'],snapshot,[dict(platform_id='same-url',title='标题',content=content,
            source_url='https://example.com/insurance',author='来源',search_offset=0)])

    def api(self):
        def user(authorization:str=Header('')):
            if authorization!='Bearer test':raise HTTPException(401)
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(user,lambda:self.store))
        client=TestClient(app)
        self.addCleanup(client.close)
        return client

    def test_legacy_snapshot_sentiment_is_absent_from_readback_details_and_new_archive(self):
        task = self.task(); self.page(task, '原始摘要保持不变'); self.store.finish(task['id'], 'done')
        with self.store.connect() as db:
            stored = json.loads(db.execute('SELECT records_json FROM baidu_page_results WHERE task_id=?', (task['id'],)).fetchone()[0])
            stored[0].update(sentiment='negative', sentiment_score=-1)
            db.execute('UPDATE baidu_page_results SET records_json=? WHERE task_id=?', (json.dumps(stored), task['id']))
        rows = self.store.posts('baidu', task_id=task['id'])['items']
        record = self.store.baidu_results.post(task['id'], rows[0]['id'])
        readback = self.store.baidu_results.read(task['id'])['results'][0]
        for item in (rows[0], record, readback):
            self.assertNotIn('sentiment', item)
            self.assertNotIn('sentiment_score', item)
            self.assertEqual(item['content'], '原始摘要保持不变')
        path = self.store.baidu_results.archive(task['id'])
        with ZipFile(path) as archive:
            exported = json.loads(archive.read('结果.json'))['results'][0]
            self.assertNotIn('sentiment', exported)
            self.assertNotIn('sentiment_score', exported)

    def test_new_collection_does_not_overwrite_old_task_result_content(self):
        first=self.task();self.page(first,'第一次采集的原有摘要');self.store.finish(first['id'],'done')
        second=self.task();self.page(second,'第二次采集更新的摘要');self.store.finish(second['id'],'done')
        self.assertTrue(hasattr(self.store,'baidu_results'),'Baidu tasks need immutable per-run results')
        original=self.store.baidu_results.read(first['id'])
        latest=self.store.baidu_results.read(second['id'])
        self.assertEqual(original['results'][0]['content'],'第一次采集的原有摘要')
        self.assertEqual(latest['results'][0]['content'],'第二次采集更新的摘要')
        self.assertTrue(original['snapshot_complete'])
        self.assertEqual(len(original['related_searches']),2)

    def test_original_list_detail_and_csv_read_the_task_snapshot(self):
        first=self.task();self.page(first,'第一次原文');self.store.finish(first['id'],'done')
        second=self.task();self.page(second,'第二次更新');self.store.finish(second['id'],'done')
        client=self.api();client.headers['Authorization']='Bearer test'
        base='/api/desktop/media'
        data=client.get(base+'/posts',params={'platform':'baidu','task_id':first['id'],'q':'第一次'}).json()
        self.assertEqual(data['total'],1)
        self.assertEqual(data['items'][0]['content'],'第一次原文')
        post_id=data['items'][0]['id']
        self.assertEqual(client.get(base+f'/posts/{post_id}',params={'task_id':first['id']}).json()['content'],'第一次原文')
        self.assertEqual(client.get(base+f'/posts/{post_id}').json()['content'],'第二次更新')
        self.assertEqual(client.get(base+f'/posts/{post_id}',params={'task_id':999}).status_code,404)
        self.assertEqual(client.get(base+'/posts',params={'platform':'baidu','task_id':first['id'],'q':'第二次'}).json()['total'],0)
        self.assertEqual(self.store.posts('baidu',task_id=first['id'])['items'][0]['data']['content'],'第一次原文')
        exported=client.get(base+'/export',params={'platform':'baidu','task_id':first['id']})
        rows=list(csv.reader(io.StringIO(exported.content.decode('utf-8-sig'))))
        self.assertEqual(rows[1][2],'第一次原文')

    def test_archive_contains_original_results_both_modules_task_parameters_and_links(self):
        task=self.task();self.page(task,'=FORMULA 内容');self.store.finish(task['id'],'paused','user_pause','已暂停')
        path=self.store.baidu_results.archive(task['id'])
        self.assertEqual(path,self.root/'results'/'baidu'/f'task-{task["id"]}.zip')
        with ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(set(archive.namelist()),{'任务信息.json','结果.json','搜索结果.csv','相关搜索.csv'})
            data=json.loads(archive.read('结果.json'))
            self.assertEqual(data['task']['status'],'paused')
            self.assertEqual(data['task']['options'],{'strict_entity':False,'max_pages':1,'aliases':[]})
            self.assertEqual(data['results'][0]['source_url'],'https://example.com/insurance')
            self.assertEqual({row['section'] for row in data['related_searches']},{'related_search','people_also_search'})
            csv_rows=list(csv.reader(io.StringIO(archive.read('搜索结果.csv').decode('utf-8-sig'))))
            self.assertEqual(csv_rows[1][1],"'=FORMULA 内容")
            self.assertTrue(data['snapshot_complete'])
        self.assertEqual(self.store.baidu_results.info(task['id'])['state'],'saved')
        self.assertEqual(self.store.tasks('baidu',summary=True)['items'][0]['result_save_state'],'saved')

    def test_failed_atomic_publish_retains_previous_archive_and_snapshot(self):
        task=self.task();self.page(task,'已保存内容');self.store.finish(task['id'],'done')
        path=self.store.baidu_results.archive(task['id']);before=path.read_bytes()
        with patch('desktop.result_archive.os.replace',side_effect=OSError('disk failure')):
            with self.assertRaises(OSError):self.store.baidu_results.archive(task['id'])
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(list(path.parent.glob('.task-results-*.tmp')),[])
        self.assertEqual(self.store.baidu_results.info(task['id'])['state'],'error')
        self.assertEqual(self.store.baidu_results.read(task['id'])['results'][0]['content'],'已保存内容')
        self.assertEqual(self.store.get_task(task['id'])['status'],'done')
        path.unlink()
        self.store.baidu_results.archive(task['id'])
        path.unlink()
        self.assertEqual(self.store.baidu_results.info(task['id'])['state'],'missing')

    def test_snapshot_failure_rolls_back_posts_related_terms_and_task_counts(self):
        task=self.task()
        with self.store.connect() as db:
            db.execute("CREATE TRIGGER reject_snapshot BEFORE INSERT ON baidu_page_results BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.page(task,'不能部分保存')
        self.assertEqual(self.store.posts('baidu')['total'],0)
        self.assertEqual(self.store.related.list()['pages_captured'],0)
        self.assertEqual(self.store.get_task(task['id'])['collected'],0)

    def test_worker_preserves_partial_results_in_database_without_packaging_risk_stop(self):
        from desktop.media_worker import execute
        from desktop.media_collector import MediaRisk
        task=self.task();calls=[]
        async def collector(task,on_batch,checkpoint):
            calls.append(1);self.page(task,'验证前已保存的内容');raise MediaRisk('fixture verification')
        asyncio.run(execute(self.store,task,{}, {'baidu':'native:baidu'},native_collector=collector))
        self.assertEqual(calls,[1])
        self.assertEqual(self.store.get_task(task['id'])['status'],'risk')
        self.assertEqual(self.store.baidu_results.info(task['id'])['state'],'not_generated')
        self.assertFalse(self.store.baidu_results.path(task['id']).exists())
        data=self.store.baidu_results.read(task['id'])
        self.assertEqual(data['task']['status'],'risk')
        self.assertEqual(data['results'][0]['content'],'验证前已保存的内容')

    def test_worker_success_only_saves_to_database_until_export_is_explicitly_requested(self):
        from desktop.media_worker import execute
        task=self.task();calls=[]
        async def collector(task,on_batch,checkpoint):
            calls.append(1);self.page(task,'成功保存到数据库');return {'reason':'target_reached'}
        asyncio.run(execute(self.store,task,{}, {'baidu':'native:baidu'},native_collector=collector))
        self.assertEqual(calls,[1])
        self.assertEqual(self.store.get_task(task['id'])['status'],'done')
        self.assertEqual(self.store.baidu_results.info(task['id'])['state'],'not_generated')
        self.assertFalse(self.store.baidu_results.path(task['id']).exists())
        self.assertEqual(self.store.baidu_results.read(task['id'])['results'][0]['content'],'成功保存到数据库')
        # A later user-requested export remains available and never recollects.
        self.assertTrue(self.store.baidu_results.archive(task['id']).is_file())
        self.assertEqual(calls,[1])

    def test_exports_require_oa_and_do_not_start_any_collection(self):
        task=self.task();self.page(task,'已采摘要');client=self.api()
        base=f'/api/desktop/media/tasks/{task["id"]}/results'
        self.assertEqual(client.get(base).status_code,401)
        self.assertEqual(client.get(base+'/export').status_code,401)
        client.headers['Authorization']='Bearer test'
        self.assertEqual(client.get(base+'/export').status_code,409)
        self.store.finish(task['id'],'done')
        response=client.get(base+'/export')
        self.assertEqual(response.headers['content-type'],'application/zip')
        with ZipFile(io.BytesIO(response.content)) as archive:self.assertIsNone(archive.testzip())
        self.assertEqual(client.get(base).json()['archive']['state'],'saved')
        with patch('desktop.result_archive.os.replace',side_effect=OSError('fixture disk failure')):
            failed=client.get(base+'/export')
        self.assertEqual(failed.status_code,503)
        self.assertEqual(client.get(base).json()['archive']['state'],'error')
        self.assertEqual(self.store.get_task(task['id'])['status'],'done')
        self.assertEqual(client.get('/api/desktop/media/tasks/999/results').status_code,404)
        self.assertEqual(client.get('/api/desktop/media/tasks/0/results').status_code,422)
        other=self.store.enqueue('weibo','其他',{})
        self.assertEqual(client.get(f'/api/desktop/media/tasks/{other["id"]}/results').status_code,409)
        self.assertEqual(self.store.tasks('baidu')['total'],1)

    def test_legacy_records_are_exportable_but_never_presented_as_original_task_snapshots(self):
        task=self.task()
        self.store.ingest(task['id'],[dict(platform_id='old',content='历史共享记录',source_url='https://example.com/old')])
        self.store.finish(task['id'],'done')
        data=self.store.baidu_results.read(task['id'])
        self.assertFalse(data['snapshot_complete'])
        self.assertEqual(data['snapshot_source'],'legacy_current_records')
        self.assertEqual(data['legacy_current_record_count'],1)
        self.assertEqual(data['results'][0]['content'],'历史共享记录')
        self.assertTrue(self.store.baidu_results.archive(task['id']).is_file())


if __name__=='__main__':unittest.main()
