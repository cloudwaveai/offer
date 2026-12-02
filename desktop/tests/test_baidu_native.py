"""Native Baidu orchestration, cancellation and partial-save regression tests."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'collector')]

from desktop.media_native_baidu import collect_baidu, NativeBaiduSession, source_records
from desktop.media_collector import MediaPaused, MediaRisk, MediaTransport
from desktop.media_store import MediaStore
from desktop.media_worker import execute


def page(*ids,next_url=''):
    return {'state':'ready','page':0,'rows':[{'title':'半糖新闻 '+str(pid),'snippet':'半糖实际搜索摘要',
            'author':'来源网站','source_url':'https://example.com/'+str(pid)} for pid in ids],
            'next_url':next_url,'empty':not ids}


class FakeNative:
    def __init__(self,pages): self.pages=pages;self.offset=0;self.calls=[];self.released=False;self.waited=False
    async def __aenter__(self): return self
    async def __aexit__(self,*args): self.released=True
    async def call(self,action):
        self.calls.append(action)
        if action=='read': return self.pages[self.offset]
        if action=='next':
            if not self.waited: self.waited=True;return {'state':'cooldown','retry_after':60}
            self.offset+=1;return {'state':'loading'}
        raise AssertionError(action)


class NativeBaiduTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock=0
        async def wait(seconds): self.clock+=seconds
        patches=[patch('desktop.media_native_baidu.time',SimpleNamespace(monotonic=lambda:self.clock)),
                 patch('desktop.media_native_baidu.asyncio.sleep',wait),patch('desktop.media_native_baidu.random.uniform',return_value=0)]
        for item in patches: item.start();self.addCleanup(item.stop)

    async def test_first_page_has_no_fixed_delay_and_next_page_is_deduplicated(self):
        session=FakeNative([page(1,next_url='https://www.baidu.com/s?wd=x&pn=10'),page(1,2)])
        batches=[]
        result=await collect_baidu({'id':1,'keyword':'半糖','options':{'max_pages':2}},batches.extend,lambda _:True,lambda _:session)
        self.assertEqual(result['reason'],'last_page')
        self.assertEqual(len(batches),2)
        self.assertEqual(session.calls,['read','next','next','read'])
        self.assertEqual(self.clock,60)
        self.assertTrue(session.released)
        session=FakeNative([page(1)])
        await collect_baidu({'id':1,'keyword':'半糖','options':{'max_items':1}},lambda rows:None,lambda _:True,lambda _:session)
        self.assertEqual(session.calls,['read'])

    async def test_final_page_browses_pending_images_before_finishing_and_persists_them_without_revisit(self):
        image={'kind':'image','order':0,'urls':['https://img.example/a.png'],'status':'not_received'}
        initial=page(1,next_url='https://www.baidu.com/s?wd=x&pn=10');initial['rows'][0]['media']=[image]
        class Session(FakeNative):
            async def call(self,action):
                if action!='browse':return await super().call(action)
                self.calls.append(action)
                return {**initial,'rows':[{**initial['rows'][0],'media':[{**image,'status':'saved','asset_id':'a'*64+'.png'}]}]}
        session=Session([initial]);saved=[]
        result=await collect_baidu({'id':1,'keyword':'半糖','options':{'max_pages':1}},lambda _:None,lambda _:True,lambda _:session,
            on_page=lambda snapshot,rows:saved.append(rows))
        self.assertEqual(result['reason'],'page_limit_reached')
        self.assertEqual(session.calls,['read','browse'])
        self.assertEqual(saved[-1][0]['media'][0]['status'],'saved')
        self.assertEqual(saved[-1][0]['source_url'],saved[0][0]['source_url'])
        self.assertTrue(session.released)

    async def test_pause_saves_current_batch_and_never_navigates_again(self):
        session=FakeNative([page(1,next_url='https://www.baidu.com/s?wd=x&pn=10')]);saved=[]
        with self.assertRaises(MediaPaused):
            await collect_baidu({'id':1,'keyword':'半糖','options':{}},saved.extend,lambda _:not saved,lambda _:session)
        self.assertEqual(len(saved),1)
        self.assertEqual(session.calls,['read'])
        self.assertTrue(session.released)

    async def test_full_first_page_keeps_every_result_and_does_not_navigate(self):
        session=FakeNative([page(1,2,3,next_url='https://www.baidu.com/s?wd=x&pn=10')]);saved=[]
        result=await collect_baidu({'id':1,'keyword':'环平保险','options':{'max_items':100,'max_scrolls':0}},
            lambda _:self.fail('page callback owns writes'),lambda _:True,lambda _:session,
            on_page=lambda snapshot,rows:saved.extend(rows))
        self.assertEqual(len(saved),3);self.assertEqual(session.calls,['read'])
        self.assertEqual(result['reason'],'page_limit_reached')

    async def test_target_count_never_cuts_a_baidu_page_in_the_middle(self):
        first=page(1,2,3,next_url='https://www.baidu.com/s?wd=x&pn=10')
        second=page(4,5,next_url='https://www.baidu.com/s?wd=x&pn=20');second['page']=10
        session=FakeNative([first,second]);saved=[]
        result=await collect_baidu({'id':1,'keyword':'环平保险','options':{'max_items':1,'max_pages':2}},
            lambda _:self.fail('page callback owns writes'),lambda _:True,lambda _:session,
            on_page=lambda snapshot,rows:saved.extend(rows))
        self.assertEqual(len(saved),5);self.assertEqual(session.calls,['read','next','next','read'])
        self.assertEqual(result['reason'],'page_limit_reached')

    async def test_missing_control_pauses_without_site_block_or_anomaly_cooldown(self):
        from desktop.media_collector import MediaInputNotSent
        with tempfile.TemporaryDirectory() as temporary:
            store=MediaStore(Path(temporary)/'media.sqlite3')
            task=store.enqueue('baidu','环平保险',{});task=store.claim()
            with patch('desktop.media_native_baidu.NativeBaiduSession.__aenter__',side_effect=MediaInputNotSent('missing control')):
                await execute(store,task,{}, {'baidu':'native:baidu'})
            result=store.get_task(task['id'])
            self.assertEqual((result['status'],result['reason'],result['collected']),('paused','input_not_sent',0))
            self.assertFalse(next(row for row in store.sources() if row['platform']=='baidu')['blocked'])
            with store.connect() as db:
                action=db.execute('SELECT outcome FROM safety_actions WHERE task_id=?',(task['id'],)).fetchone()
                self.assertEqual(action[0],'blocked_before_send')
                safety=db.execute("SELECT next_task_at,anomalies,next_action_at FROM safety_state WHERE platform='baidu'").fetchone()
                self.assertEqual((safety['next_task_at'],safety['anomalies']),(0,0))
                self.assertGreater(safety['next_action_at'],0)

    def test_worker_restart_recovers_uncertain_progress_without_replaying_a_search(self):
        from desktop.media_worker import run
        with tempfile.TemporaryDirectory() as temporary:
            store=MediaStore(Path(temporary)/'media.sqlite3')
            task=store.enqueue('baidu','环平保险',{});store.claim()
            from desktop.media_safety import POLICY
            action=store.reserve_action(task['id'],'search',POLICY,1000)
            self.assertEqual(action['state'],'allowed')
            def stop(_):raise SystemExit()
            with patch('desktop.media_worker.MediaStore',return_value=store), \
                 patch('desktop.media_worker.time',SimpleNamespace(monotonic=lambda:100,sleep=stop)), \
                 patch('desktop.media_worker.asyncio.run',side_effect=AssertionError('Must not replay collection')):
                with self.assertRaises(SystemExit):run()
            self.assertEqual(store.get_task(task['id'])['status'],'paused')
            with store.connect() as db:
                self.assertEqual(db.execute('SELECT outcome FROM safety_actions').fetchone()[0],'uncertain')
                self.assertIsNotNone(db.execute('SELECT heartbeat_at FROM worker_state').fetchone())

    async def test_native_pre_input_failure_code_is_preserved_without_retry(self):
        import httpx
        from desktop.media_collector import MediaInputNotSent
        calls=[]
        def respond(request):
            calls.append(request.url.path)
            return httpx.Response(503,json={'success':False,'code':'BAIDU_INPUT_NOT_SENT'})
        original=httpx.AsyncClient
        with patch.dict(os.environ,{'OFFER_CONTROL_PORT':'1','OFFER_CONTROL_TOKEN':'offline-token'}), \
             patch('desktop.media_native_baidu.httpx.AsyncClient',side_effect=lambda **kwargs:original(transport=httpx.MockTransport(respond),**kwargs)):
            with self.assertRaises(MediaInputNotSent) as failure:
                async with NativeBaiduSession({'id':1,'keyword':'环平保险'}):pass
        self.assertTrue(failure.exception.not_sent)
        self.assertEqual(calls,['/action/baidu-start'])

    async def test_page_callback_keeps_repeated_hits_on_later_pages_without_extra_navigation(self):
        first=page(1,next_url='https://www.baidu.com/s?wd=x&pn=10');second=page(1,2);second['page']=10
        session=FakeNative([first,second]);pages=[]
        await collect_baidu({'id':1,'keyword':'半糖','options':{'max_pages':2}},lambda _:self.fail('page callback owns writes'),
            lambda _:True,lambda _:session,on_page=lambda snapshot,rows:pages.append((snapshot['page'],rows)))
        self.assertEqual([len(rows) for _,rows in pages],[1,2])
        self.assertEqual(pages[1][1][0]['platform_id'],pages[0][1][0]['platform_id'])
        self.assertEqual(pages[1][1][0]['search_offset'],10)
        self.assertEqual(session.calls,['read','next','next','read'])

    async def test_worker_uses_native_target_without_ports_and_preserves_results_on_verification(self):
        session=FakeNative([page(1,next_url='https://www.baidu.com/s?wd=x&pn=10'),{'state':'risk','message':'百度安全验证'}])
        async def native(task,on_batch,checkpoint): return await collect_baidu(task,on_batch,checkpoint,lambda _:session)
        with tempfile.TemporaryDirectory() as temporary:
            store=MediaStore(Path(temporary)/'media.sqlite3')
            task=store.enqueue('baidu','半糖',{'max_pages':2});store.claim()
            cdp=AsyncMock(side_effect=AssertionError('CDP must not be used for Baidu'))
            await execute(store,task,{}, {'baidu':'native:baidu'},collector=cdp,native_collector=native)
            cdp.assert_not_awaited()
            self.assertEqual(store.get_task(task['id'])['status'],'risk')
            self.assertEqual(store.posts('baidu')['total'],1)
            self.assertTrue(next(item for item in store.sources() if item['platform']=='baidu')['blocked'])
        self.assertTrue(session.released)

    async def test_unrecognized_results_fail_instead_of_returning_empty_success(self):
        session=FakeNative([{'state':'ready','rows':[],'empty':False}])
        with self.assertRaisesRegex(MediaTransport,'45 秒'):
            await collect_baidu({'id':1,'keyword':'半糖','options':{}},lambda rows:None,lambda _:True,lambda _:session)
        self.assertEqual(session.offset,0)
        self.assertTrue(session.released)

    async def test_cold_page_can_load_for_35_seconds_without_replaying_navigation(self):
        outer=self
        class ColdPage(FakeNative):
            async def call(self,action):
                if action=='read' and outer.clock<35:
                    self.calls.append(action);return {'state':'loading'}
                return await super().call(action)
        session=ColdPage([page(1)]);saved=[]
        result=await collect_baidu({'id':1,'keyword':'半糖','options':{'max_items':1}},saved.extend,lambda _:True,lambda _:session)
        self.assertEqual(result['reason'],'last_page');self.assertEqual(len(saved),1)
        self.assertGreaterEqual(self.clock,35);self.assertNotIn('next',session.calls)

    async def test_transport_failure_does_not_replay_navigation_and_releases_lease(self):
        import httpx
        calls=[]
        def respond(request):
            calls.append(request.url.path)
            self.assertEqual(request.headers['authorization'],'Bearer offline-token')
            action=request.url.path.rsplit('-',1)[-1]
            if action=='next': raise httpx.ReadTimeout('unknown navigation acknowledgement')
            return httpx.Response(200,json={'success':True,'result':{'lease':'test-lease'} if action=='start' else {'released':True}})
        original=httpx.AsyncClient
        with patch.dict(os.environ,{'OFFER_CONTROL_PORT':'1','OFFER_CONTROL_TOKEN':'offline-token'}), \
             patch('desktop.media_native_baidu.httpx.AsyncClient',side_effect=lambda **kwargs:original(transport=httpx.MockTransport(respond),**kwargs)):
            with self.assertRaises(MediaTransport):
                async with NativeBaiduSession({'id':1,'keyword':'半糖'}) as session:
                    await session.call('next')
        self.assertEqual(calls,['/action/baidu-start','/action/baidu-next','/action/baidu-release'])

    def test_saved_fields_identify_search_snippet_and_keep_real_links(self):
        rows=source_records(page(1)['rows'],'半糖',10)
        self.assertEqual(rows[0]['source_url'],'https://example.com/1')
        self.assertEqual(rows[0]['content_scope'],'search_snippet')
        self.assertEqual(rows[0]['search_offset'],10)
        self.assertIsNone(rows[0]['published_at'])

    async def test_natural_pagination_enriches_only_the_previous_page_with_visible_images(self):
        first=page(1,next_url='https://www.baidu.com/s?wd=x&pn=10')
        second=page(2);second['page']=10
        enriched={**first,'rows':[{**first['rows'][0],'media':[{'kind':'image','status':'saved','asset_id':'a'*64+'.png'}]}]}
        class WithImages(FakeNative):
            async def call(self,action):
                result=await super().call(action)
                return {**result,'previous_page':enriched} if action=='next' and result.get('state')=='loading' else result
        session=WithImages([first,second]);saved=[]
        result=await collect_baidu({'id':1,'keyword':'关键词','options':{'max_pages':2}},lambda _:None,lambda _:True,
                                  lambda _:session,on_page=lambda snapshot,rows:saved.append((snapshot['page'],rows)))
        self.assertEqual(result['reason'],'last_page')
        self.assertEqual([offset for offset,_ in saved],[0,0,10])
        self.assertEqual(saved[1][1][0]['media'][0]['asset_id'],'a'*64+'.png')
        self.assertEqual(session.calls,['read','next','next','read'])


if __name__=='__main__': unittest.main()
