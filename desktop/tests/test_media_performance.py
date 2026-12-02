"""Query, payload, deduplication and async lifetime regressions; no live sites."""
import asyncio
from contextlib import contextmanager
import hashlib
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'collector')]
from desktop.media_dedup import FingerprintIndex
from desktop.media_legacy import dedup
from desktop.media_store import MediaStore
from desktop.media_api import create_router
from crawler.safe_session import SafeSession


class DedupTest(unittest.TestCase):
    def test_index_matches_brute_force_including_all_three_bit_changes(self):
        rng=random.Random(912)
        rows=[{'id':i+1,'fingerprint':f'{rng.getrandbits(64):016x}','content_length':100} for i in range(1000)]
        index=FingerprintIndex(rows)
        for row in rows[:100]:
            for count in range(4):
                value=int(row['fingerprint'],16)
                for bit in rng.sample(range(64),count): value^=1<<bit
                expected=next((r['id'] for r in rows if (value^int(r['fingerprint'],16)).bit_count()<=3),None)
                self.assertEqual(index.match(f'{value:016x}',100),expected)
        row=rows[0]
        index.remove(row['id'])
        self.assertIsNone(index.match(row['fingerprint'],100))
        index.add(row['id'],row['fingerprint'],10)
        self.assertIsNone(index.match(row['fingerprint'],100))

    def test_weighted_simhash_preserves_the_legacy_fingerprint(self):
        samples=['', '半糖 半糖 半糖 投放', 'a a a b', '投诉，退款！元保 水滴', '重复测试内容'*100]
        for value in samples:
            vector=[0]*64
            for token in dedup._tokenize(value):
                hashed=int(hashlib.md5(token.encode()).hexdigest(),16)
                for bit in range(64): vector[bit]+=1 if (hashed>>bit)&1 else -1
            reference=sum(1<<bit for bit,weight in enumerate(vector) if weight>0)
            self.assertEqual(dedup.simhash(value),reference)


class TracedStore(MediaStore):
    def __init__(self,path):
        self.statements=[]
        super().__init__(path)
    @contextmanager
    def connect(self):
        with super().connect() as db:
            db.set_trace_callback(self.statements.append)
            yield db


class StorePerformanceTest(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store=TracedStore(Path(temporary.name)/'media.sqlite3')

    def test_idle_checks_do_not_take_write_locks_and_heartbeat_does_not_write_each_second(self):
        store=self.store
        store.statements.clear();store.schedule_due();store.claim()
        self.assertNotIn('BEGIN IMMEDIATE',store.statements)
        with patch('desktop.media_store.time.time',return_value=1000):
            task=store.enqueue('weibo','测试',{})
            store.claim();store.statements.clear()
            for _ in range(60): self.assertTrue(store.checkpoint(task['id']))
            self.assertFalse(any(sql.startswith('UPDATE tasks') for sql in store.statements))
        with patch('desktop.media_store.time.time',return_value=1021):
            store.checkpoint(task['id'])
            self.assertEqual(sum(sql.startswith('UPDATE tasks') for sql in store.statements),1)
            store.checkpoint(task['id'],'等待页面')
            self.assertEqual(store.get_task(task['id'])['message'],'等待页面')
            store.pause(task['id'])
            self.assertFalse(store.checkpoint(task['id']))

    def test_summary_lists_keep_full_content_in_details_and_exports_and_cache_the_store(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        store=self.store;calls=[]
        def factory(): calls.append(1);return store
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(lambda:True,factory))
        task=store.enqueue('weibo','测试',{'strict_entity':False});store.claim()
        content='完整测试正文'*1000
        store.ingest(task['id'],[dict(platform_id='1',content=content,source_url='https://m.weibo.cn/detail/1',raw='x'*20000)])
        store.statements.clear()
        with TestClient(app) as client:
            for _ in range(3): client.get('/api/desktop/media/sources')
            result=client.get('/api/desktop/media/posts',params={'platform':'weibo','page':999}).json()
            self.assertEqual(result['page'],1)
            summary=result['items'][0]
            self.assertLessEqual(len(summary['content']),300)
            self.assertNotIn('data',summary)
            self.assertEqual(client.get(f"/api/desktop/media/posts/{summary['id']}").json()['content'],content)
            self.assertIn(content,client.get('/api/desktop/media/export',params={'platform':'weibo'}).text)
        self.assertEqual(len(calls),1)
        self.assertFalse(any('CREATE TABLE' in sql or 'journal_mode' in sql for sql in store.statements))

    def test_task_filter_uses_link_index_and_reopening_preserves_data(self):
        task=self.store.enqueue('weibo','测试',{});self.store.claim()
        self.store.ingest(task['id'],[dict(platform_id='1',content='测试',source_url='https://m.weibo.cn/detail/1')])
        source,where,args=self.store.post_query('weibo',task_id=task['id'])
        with self.store.connect() as db:
            plan=' '.join(row['detail'] for row in db.execute('EXPLAIN QUERY PLAN SELECT p.id FROM '+source+' WHERE '+where,args))
        self.assertIn('task_id=?',plan)
        reopened=MediaStore(self.store.path)
        self.assertEqual(reopened.posts('weibo',task_id=task['id'])['total'],1)


class SessionLifetimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_body_tasks_and_reader_are_cancelled_and_awaited_on_exit(self):
        session=SafeSession('owned',lambda url:True,lambda *args:None)
        session._body_task_limit=1
        async def body(*args): await asyncio.sleep(30)
        session._fetch_body=body
        session._reader=asyncio.create_task(asyncio.sleep(30))
        session._req_url={'one':'https://example.com/one','two':'https://example.com/two'}
        for rid in ('one','two'):
            session._dispatch_event({'method':'Network.loadingFinished','params':{'requestId':rid}})
        self.assertEqual(len(session._body_tasks),1)
        self.assertTrue(session.target_gone)
        tasks=list(session._body_tasks)+[session._reader]
        await session.__aexit__(None,None,None)
        self.assertTrue(all(task.done() for task in tasks))
        self.assertFalse(session._body_tasks)
        self.assertFalse(session._req_url)

    async def test_failed_response_and_empty_dom_search_release_tracking(self):
        session=SafeSession('owned',lambda url:True,lambda *args:None)
        session._req_url={'one':'https://example.com/one'}
        session._dispatch_event({'method':'Network.loadingFailed','params':{'requestId':'one'}})
        self.assertFalse(session._req_url)
        session._refresh_doc=AsyncMock(return_value=True)
        session._session_cmd=AsyncMock(side_effect=[{'searchId':'empty-search','resultCount':0},{}])
        self.assertEqual(await session._search_nodes('.missing'),[])
        self.assertEqual(session._session_cmd.call_args.args[0],'DOM.discardSearchResults')

    async def test_send_failure_does_not_leave_pending_futures(self):
        session=SafeSession('owned',lambda url:True,lambda *args:None)
        session._ws=AsyncMock()
        session._ws.send.side_effect=OSError('closed')
        with self.assertRaises(OSError):
            await session._command('Target.setDiscoverTargets',{'discover':True})
        self.assertFalse(session._pending)


if __name__=='__main__': unittest.main()
