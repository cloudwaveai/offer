"""Offline source fixtures and end-to-end durable task tests; no platform traffic."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'collector'),str(ROOT/'backend')]

from desktop.media_store import MediaStore
from desktop.media_api import Options, create_router
from desktop.media_parsers import parse_dom, parse_response, page_problem
from desktop.media_collector import (collect, apply_douyin_filters, SearchSession, MediaPaused, MediaRisk, MediaTransport,
                                     search_url, search_page_matches, stamp)
from desktop.media_worker import execute


def post(pid='1',content='半糖服务的用户反馈',**kwargs):
    return dict(platform_id=pid,content=content,author='用户',source_url='https://m.weibo.cn/detail/'+pid,
                published_at='2026-11-01T10:00:00+08:00',**kwargs)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store=MediaStore(Path(self.temporary.name)/'media.sqlite3')

    def task(self,platform='weibo',keyword='半糖',**options):
        item=self.store.enqueue(platform,keyword,{**Options().model_dump(),**options})
        return self.store.claim() if item['status']=='pending' else item

    def test_collected_words_do_not_create_sentiment_and_old_labels_are_not_published(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        task = self.task()
        content = '半糖投诉、退款、推荐、满意都是原文内容，不作情感推断'
        self.store.ingest(task['id'], [post('no-classifier', content)])
        with self.store.connect() as database:
            saved = database.execute('SELECT id,content,sentiment,sentiment_score FROM posts').fetchone()
            self.assertEqual(saved['content'], content)
            self.assertEqual(saved['sentiment'], '')
            self.assertEqual(saved['sentiment_score'], 0)
            post_id = saved['id']
            database.execute("UPDATE posts SET sentiment='positive',sentiment_score=1 WHERE id=?", (post_id,))
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.include_router(create_router(lambda: 'member', lambda: self.store))
        with TestClient(app) as client:
            base = '/api/desktop/media'
            listing = client.get(base + '/posts', params={'platform':'weibo'}).json()['items'][0]
            detail = client.get(base + f'/posts/{post_id}').json()
            for record in (listing, detail):
                self.assertNotIn('sentiment', record)
                self.assertNotIn('sentiment_score', record)
                self.assertEqual(record['content'], content)
            exported = client.get(base + '/export', params={'platform':'weibo'}).text
            self.assertNotIn('情感', exported.splitlines()[0])
            self.assertNotIn('positive', exported)
            self.assertIn(content, exported)

    def test_opinion_data_reopens_all_four_platforms_with_authenticated_list_detail_and_export(self):
        from fastapi import FastAPI, Header, HTTPException
        from fastapi.testclient import TestClient
        expected = {}
        for platform in ('douyin', 'weibo', 'toutiao', 'baidu'):
            task = self.task(platform)
            content = f'{platform} 半糖投诉退款记录 ' + (platform + '保存的正文。') * 70
            record = post('shared-id', content, title=platform + '记录')
            record['source_url'] = 'https://example.com/' + platform + '/shared-id'
            self.store.ingest(task['id'], [record]); self.store.finish(task['id'], 'done')
            expected[platform] = content
        reopened = MediaStore(self.store.path)
        dispatch = Mock(side_effect=AssertionError('Saved data reads must not operate platform pages'))
        def member(authorization: str = Header('')):
            if authorization != 'Bearer saved-data-member': raise HTTPException(401)
        application = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        application.include_router(create_router(member, lambda: reopened, dispatch))
        with TestClient(application) as client:
            base = '/api/desktop/media'
            self.assertEqual(client.get(base + '/posts', params={'platform':'weibo'}).status_code, 401)
            client.headers['Authorization'] = 'Bearer saved-data-member'
            for platform, content in expected.items():
                params = {'platform':platform, 'q':'投诉', 'include_duplicates':True}
                result = client.get(base + '/posts', params=params).json()
                self.assertEqual(result['total'], 1)
                item = result['items'][0]
                self.assertEqual(item['platform'], platform)
                self.assertEqual(item['title'], platform + '记录')
                self.assertEqual(item['content'], content[:300])
                self.assertNotIn('data', item)
                detail = client.get(base + f"/posts/{item['id']}").json()
                self.assertEqual(detail['content'], content)
                self.assertEqual(detail['author'], '用户')
                self.assertEqual(detail['source_url'], 'https://example.com/' + platform + '/shared-id')
                exported = client.get(base + '/export', params=params)
                self.assertEqual(exported.status_code, 200)
                self.assertIn(content, exported.text)
                self.assertIn(detail['source_url'], exported.text)
            dispatch.assert_not_called()
            self.assertEqual(reopened.tasks('weibo')['total'], 1, 'Viewing data must not start another task')

    def test_queue_dedup_exact_and_near_duplicate_records_remain_saved(self):
        task=self.task(strict_entity=True)
        same=self.store.enqueue('weibo','半糖',{})
        self.assertEqual(task['id'],same['id'])
        content='半糖的服务体验与售后处理需要持续关注，消费者在这里记录完整的实际体验和沟通过程。'
        self.store.ingest(task['id'],[post('1',content),post('1',content),post('2',content),post('3','其他内容')])
        saved=self.store.get_task(task['id'])
        self.assertEqual((saved['collected'],saved['saved'],saved['duplicates'],saved['irrelevant']),(2,1,1,1))
        self.assertEqual(self.store.posts('weibo')['total'],1)
        self.assertEqual(self.store.posts('weibo',include_duplicates=True)['total'],2)
        self.store.ingest(task['id'],[post('1',content)])
        self.assertEqual(self.store.get_task(task['id'])['collected'],2)
        self.assertIsNone(self.store.post(1)['duplicate_of'])
        self.store.finish(task['id'],'done')
        task=self.task()
        self.store.ingest(task['id'],[post('1','半糖服务差，投诉要求退款')])
        record=self.store.post(1)
        self.assertEqual(record['content'],'半糖服务差，投诉要求退款')
        self.assertNotIn('sentiment', record)
        self.assertEqual(self.store.get_task(task['id'])['duplicates'],1)
        self.assertIsNone(self.store.post(2)['duplicate_of'])
        self.assertEqual(self.store.posts('weibo')['total'],2)

    def test_partial_results_pause_recovery_and_platform_block(self):
        task=self.task()
        self.store.ingest(task['id'],[post()])
        self.store.pause(task['id'])
        self.assertFalse(self.store.checkpoint(task['id']))
        self.store.finish(task['id'],'done','target_reached')
        self.assertEqual(self.store.get_task(task['id'])['status'],'paused')
        self.assertEqual(self.store.posts('weibo')['total'],1)
        task=self.task()
        self.store.recover()
        self.assertEqual(self.store.get_task(task['id'])['status'],'paused')
        self.store.set_blocked('weibo',True,'验证')
        with self.assertRaises(ValueError): self.store.enqueue('weibo','半糖',{})
        self.store.set_blocked('weibo',False)
        self.assertEqual(self.store.enqueue('weibo','半糖',{})['status'],'pending')

    def test_scheduled_plan_watermark_resets_and_old_task_cannot_update_edited_plan(self):
        body=dict(platform='weibo',keyword='半糖',options=Options().model_dump(),enabled=True,interval_minutes=60)
        plan=self.store.save_plan(body)
        self.store.schedule_due();self.store.schedule_due()
        self.assertEqual(self.store.tasks('weibo')['total'],1)
        task=self.store.claim()
        self.store.finish(task['id'],'done',watermark='2026-11-01T10:00:00')
        self.assertTrue(self.store.plans('weibo')[0]['watermark'])
        task=self.store.enqueue('weibo','半糖',body['options'],plan['id']);self.store.claim()
        self.store.save_plan({**body,'keyword':'环平'},plan['id'])
        self.store.finish(task['id'],'done',watermark='2026-11-02T10:00:00')
        self.assertEqual(self.store.plans('weibo')[0]['watermark'],'')
        self.store.delete_plan(plan['id'])
        self.assertIsNone(self.store.get_task(task['id'])['plan_id'])

    def test_worker_saves_then_blocks_without_replaying_after_risk(self):
        task=self.task()
        async def fake(task,target,endpoint,on_batch,checkpoint):
            self.assertTrue(checkpoint('test'))
            on_batch([post()])
            raise MediaRisk('需要验证')
        asyncio.run(execute(self.store,task,{}, {'weibo':'native:weibo'},fake))
        self.assertEqual(self.store.get_task(task['id'])['status'],'risk')
        self.assertEqual(self.store.posts('weibo')['total'],1)
        self.assertTrue(next(item for item in self.store.sources() if item['platform']=='weibo')['blocked'])

    def test_dead_worker_finalizes_active_task_and_retains_partial_records(self):
        task=self.task()
        self.store.ingest(task['id'],[post()]);self.store.heartbeat()
        self.store.worker_stopped()
        self.assertEqual(self.store.get_task(task['id'])['reason'],'worker_exit')
        self.assertEqual(self.store.posts('weibo')['total'],1)
        self.assertFalse(self.store.sources()[0]['worker_online'])

    def test_authenticated_api_task_result_export_and_source_actions(self):
        from fastapi import FastAPI, Header, HTTPException
        from fastapi.testclient import TestClient
        def user(authorization:str=Header('')):
            if authorization!='Bearer local-test': raise HTTPException(401)
        dispatch=Mock()
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(user,lambda:self.store,dispatch))
        with TestClient(app) as client:
            base='/api/desktop/media'
            self.assertEqual(client.get(base+'/sources').status_code,401)
            client.headers['Authorization']='Bearer local-test'
            self.assertEqual(len(client.get(base+'/sources').json()['items']),4)
            self.assertEqual(client.post(base+'/sources/weibo/open').status_code,200)
            dispatch.assert_called_once_with('login-weibo')
            self.assertEqual(client.post(base+'/tasks',json={'platform':'weibo','keyword':'半糖','options':{'max_scrolls':50}}).status_code,422)
            response=client.post(base+'/tasks',json={'platform':'weibo','keyword':' 半糖 '})
            self.assertEqual(response.status_code,200,response.text)
            task=self.store.claim()
            self.assertFalse(task['options']['strict_entity'])
            self.assertEqual(task['options']['sort'],0)
            self.store.ingest(task['id'],[post('1','半糖投诉',title='=FORMULA'),post('2','半糖推荐',title='安全标题')])
            rows=client.get(base+'/posts',params={'platform':'weibo','task_id':task['id']}).json()
            self.assertEqual(rows['total'],2)
            first=rows['items'][-1]
            self.assertEqual(client.post(base+f"/posts/{first['id']}/open").status_code,409)
            self.store.finish(task['id'],'done')
            self.assertEqual(client.post(base+f"/posts/{first['id']}/open").status_code,200)
            self.assertEqual(dispatch.call_args.args[0],'browse-weibo')
            csv=client.get(base+'/export',params={'platform':'weibo','q':'投诉','task_id':task['id']})
            self.assertEqual(csv.status_code,200)
            self.assertIn("'=FORMULA",csv.text)
            self.assertNotIn('安全标题',csv.text)
            rerun=client.post(base+f"/tasks/{task['id']}/rerun").json()
            self.assertEqual(rerun['status'],'pending')
            self.store.pause(rerun['id'])
            plan_body=dict(platform='weibo',keyword='元保',options={**Options().model_dump(),'sort':2,'strict_entity':True},enabled=False,interval_minutes=60)
            plan=self.store.save_plan(plan_body)
            old=self.store.enqueue('weibo','元保',plan_body['options'],plan['id']);self.store.claim()
            self.store.finish(old['id'],'done')
            self.store.save_plan({**plan_body,'keyword':'水滴'},plan['id'])
            rerun=client.post(base+f"/tasks/{old['id']}/rerun")
            self.assertEqual(rerun.status_code,200,rerun.text)
            self.assertIsNone(rerun.json()['plan_id'])
            self.assertEqual(rerun.json()['keyword'],'元保')
            self.assertEqual(rerun.json()['options'],plan_body['options'])


class ParserTest(unittest.TestCase):
    def test_weibo_nested_cards_ids_and_douyin_mixed_notes(self):
        payload={'ok':1,'data':{'cards':[{'card_group':[{'card_group':[{'mblog':{
            'id':'000123','text':'半糖<br>投诉','user':{'id':'001','screen_name':'甲'},
            'created_at':'Sun Nov 01 10:00:00 +0800 2026'}}]}]}]}}
        rows=parse_response('weibo',payload)
        self.assertEqual(rows[0]['platform_id'],'000123')
        self.assertEqual(rows[0]['content'],'半糖\n投诉')
        aweme={'aweme_id':'000456','desc':'半糖图文','images':[{'url_list':['https://images.example/1']}],
               'author':{'uid':'001','nickname':'甲'},'statistics':{'digg_count':8},'create_time':1793498400}
        rows=parse_response('douyin',{'data':[{'aweme_mix_info':{'mix_items':[aweme,aweme]}}]})
        self.assertEqual(len(rows),1)
        self.assertIn('/note/000456',rows[0]['source_url'])
        self.assertEqual(rows[0]['attitudes'],8)

    def test_toutiao_and_baidu_save_only_real_search_cards_and_skip_ads(self):
        rows=parse_response('toutiao',{'data':[{'group_id':'123','title':'<em>半糖</em>新闻','abstract':'正文摘要','publish_time':1793498400},
                                               {'group_id':'456','title':'广告','is_ad':1}]})
        self.assertEqual(len(rows),1)
        self.assertIn('正文摘要',rows[0]['content'])
        html='''<div id="content_left"><div class="result" mu="https://example.com/article">
          <h3><a href="https://www.baidu.com/link?url=abc">半糖报道</a></h3><div class="c-abstract">搜索摘要</div></div>
          <div class="c-container" data-tuiguang="1"><h3><a href="https://example.com/ad">推广</a></h3></div>
          <div class="result"><h3><a href="javascript:evil()">伪链接</a></h3></div></div>'''
        rows=parse_dom('baidu',html)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['source_url'],'https://example.com/article')
        self.assertIn('搜索摘要',rows[0]['content'])

    def test_risk_response_and_search_identity(self):
        session=SearchSession('weibo','owned','http://127.0.0.1:1')
        session.receive('',json.dumps({'ok':0,'msg':'请先登录'}))
        self.assertTrue(session.risk)
        self.assertTrue(page_problem('<div>百度安全验证</div>','https://www.baidu.com/')[0])
        self.assertFalse(page_problem('<script>百度安全验证</script><div>结果</div>','https://www.baidu.com/')[0])
        for platform in ('douyin','weibo','toutiao','baidu'):
            self.assertTrue(search_page_matches(platform,search_url(platform,'半糖 & 元保'),'半糖 & 元保'))
            self.assertFalse(search_page_matches(platform,search_url(platform,'环平'),'半糖'))
        self.assertEqual(stamp('2026-11-01T10:00:00'),stamp('2026-11-01T02:00:00+00:00'))


class FakeSession:
    def __init__(self,rows):
        self.payloads=list(rows);self.target_gone=False;self.risk='';self.url='';self.scrolls=0;self.top=0
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def _session_cmd(self,method,params):
        if method=='Page.navigate': self.url=params['url']
        if method=='Page.getLayoutMetrics':
            return {'cssVisualViewport':{'clientWidth':1200,'clientHeight':800},
                'scrollState':{'containerId':1,'top':self.top,'height':800,'total':1800+self.scrolls*500,
                    'canScroll':True,'atEnd':False}}
        return {}
    async def html(self): return '<html>搜索结果</html>'
    async def viewport_size(self): return {'width':1200,'height':800}
    async def wheel_scroll(self,*args): self.scrolls+=1;self.top+=args[2]


class CollectorTest(unittest.IsolatedAsyncioTestCase):
    async def test_media_scroll_never_uses_invented_coordinates_for_an_unavailable_viewport(self):
        session=SearchSession('douyin','native:douyin','electron://douyin')
        session._session_cmd=AsyncMock(return_value={'cssVisualViewport':{'clientWidth':0,'clientHeight':0}})
        with self.assertRaisesRegex(MediaTransport,'视口不可用'):
            await session.viewport_size()
        session._session_cmd.return_value={'cssVisualViewport':{'clientWidth':1439,'clientHeight':920}}
        self.assertEqual(await session.viewport_size(),{'width':1439,'height':920})

    async def asyncSetUp(self):
        self.clock=0
        def monotonic(): return self.clock
        async def sleep(seconds): self.clock+=seconds
        self.patches=[patch('desktop.media_collector.time',SimpleNamespace(monotonic=monotonic)),
                      patch('desktop.media_collector.asyncio.sleep',sleep)]
        for item in self.patches: item.start();self.addCleanup(item.stop)

    async def test_bounded_search_saves_partial_and_keeps_minimum_intervals(self):
        session=FakeSession([post()]);batches=[];messages=[]
        task={'platform':'weibo','keyword':'半糖','options':{'max_items':200,'max_scrolls':2}}
        result=await collect(task,'owned','unused',batches.extend,lambda message:messages.append(message) or True,lambda *args:session)
        self.assertEqual(result['reason'],'bounded_limit')
        self.assertEqual(len(batches),1)
        self.assertEqual(session.scrolls,2)
        self.assertGreaterEqual(self.clock,360)
        self.assertTrue(any(message.startswith('等待首次读取，剩余') for message in messages))
        self.assertTrue(any(message.startswith('等待下一次读取，剩余') for message in messages))

    async def test_pause_after_first_batch_never_scrolls_or_drops_results(self):
        session=FakeSession([post()]);batches=[]
        with self.assertRaises(MediaPaused):
            await collect({'platform':'weibo','keyword':'半糖','options':{}},'owned','unused',batches.extend,
                          lambda message:not batches,lambda *args:session)
        self.assertEqual(len(batches),1)
        self.assertEqual(session.scrolls,0)

    async def test_empty_reads_before_the_bottom_do_not_claim_end_of_results(self):
        class StillScrolling(FakeSession):
            async def _session_cmd(self,method,params):
                return await super()._session_cmd(method,params)
        session=StillScrolling([post()]);batches=[]
        result=await collect({'platform':'weibo','keyword':'半糖','options':{'max_items':20,'max_scrolls':4}},
            'owned','unused',batches.extend,lambda message:True,lambda *args:session)
        self.assertEqual(result['reason'],'bounded_limit')
        self.assertEqual(session.scrolls,4)
        self.assertEqual(batches[0]['search_step'],0)

    async def test_empty_reads_at_the_bottom_stop_without_replaying_scroll(self):
        class Bottom(FakeSession):
            async def _session_cmd(self,method,params):
                result=await super()._session_cmd(method,params)
                if method=='Page.getLayoutMetrics':
                    result['scrollState'].update(top=1000,atEnd=True)
                return result
        session=Bottom([post()])
        result=await collect({'platform':'weibo','keyword':'半糖','options':{'max_items':20,'max_scrolls':9}},
            'owned','unused',lambda rows:None,lambda message:True,lambda *args:session)
        self.assertEqual(result['reason'],'no_more_results')
        self.assertEqual(session.scrolls,0)

    async def test_default_douyin_search_does_not_touch_filter_controls(self):
        session=FakeSession([])
        session.find_center=AsyncMock(side_effect=AssertionError('unexpected filter inspection'))
        await apply_douyin_filters(session,{'sort':0},AsyncMock(),AsyncMock())
        session.find_center.assert_not_awaited()

    async def test_short_result_list_at_end_finishes_without_a_false_control_error(self):
        class ShortList(FakeSession):
            viewport_size=SearchSession.viewport_size
            async def _session_cmd(self,method,params):
                if method=='Page.getLayoutMetrics':return {'cssVisualViewport':{'clientWidth':1200,'clientHeight':900},
                    'scrollState':{'containerId':17,'top':0,'height':900,'total':900,'canScroll':False,'atEnd':True}}
                return await super()._session_cmd(method,params)
        session=ShortList([post()]);batches=[]
        result=await collect({'platform':'weibo','keyword':'半糖','options':{'max_items':20,'max_scrolls':4}},
            'owned','unused',batches.extend,lambda message:True,lambda *args:session)
        self.assertEqual(result['reason'],'no_more_results')
        self.assertEqual(session.scrolls,0);self.assertEqual(len(batches),1)

    async def test_visible_douyin_end_marker_finishes_without_another_scroll(self):
        for rows,reason in (([post()],'no_more_results'),([],'empty_search')):
            session=FakeSession(rows)
            session.url=search_url('douyin','半糖')
            session.html=AsyncMock(return_value='<body><div class="nU717OFZ">暂时没有更多了</div></body>')
            session.find_center=AsyncMock(return_value={'x':100,'y':200})
            result=await collect({'platform':'douyin','keyword':'半糖','options':{'sort':0,'max_items':10,'max_scrolls':2}},
                'owned','unused',lambda rows:None,lambda message:True,lambda *args:session)
            self.assertEqual(result['reason'],reason);self.assertEqual(session.scrolls,0)

    async def test_hidden_end_marker_or_marker_inside_a_post_cannot_finish_the_list(self):
        for html in ('<body><div class="nU717OFZ" hidden>暂时没有更多了</div></body>',
                     '<body><div id="waterfall_item_1234567890123"><div class="nU717OFZ">暂时没有更多了</div></div></body>'):
            session=FakeSession([post()]);session.html=AsyncMock(return_value=html)
            session.url=search_url('douyin','半糖')
            session.find_center=AsyncMock(return_value=None)
            result=await collect({'platform':'douyin','keyword':'半糖','options':{'sort':0,'max_items':10,'max_scrolls':0}},
                'owned','unused',lambda rows:None,lambda message:True,lambda *args:session)
            self.assertEqual(result['reason'],'bounded_limit')

    async def test_unchanged_scroll_before_the_end_remains_a_control_error_without_replay(self):
        class StuckList(FakeSession):
            viewport_size=SearchSession.viewport_size
            async def _session_cmd(self,method,params):
                if method=='Page.getLayoutMetrics':return {'cssVisualViewport':{'clientWidth':1200,'clientHeight':900},
                    'scrollState':{'containerId':17,'top':0,'height':900,'total':1800,'canScroll':True,'atEnd':False}}
                return await super()._session_cmd(method,params)
        session=StuckList([post()]);batches=[]
        with self.assertRaises(MediaTransport):
            await collect({'platform':'weibo','keyword':'半糖','options':{'max_items':20,'max_scrolls':4}},
                'owned','unused',batches.extend,lambda message:True,lambda *args:session)
        self.assertEqual(session.scrolls,1);self.assertEqual(len(batches),1)

    async def test_target_counts_keyword_matches_instead_of_unrelated_candidates(self):
        session=FakeSession([post('unrelated','普通日常内容'),post('1')]);batches=[]
        async def scroll(*args):
            await FakeSession.wheel_scroll(session,*args)
            session.payloads.extend([post('1'),post('2'),post('3')])
        session.wheel_scroll=scroll
        result=await collect({'platform':'weibo','keyword':'半糖','options':{'max_items':2,'max_scrolls':1}},
            'owned','unused',batches.extend,lambda message:True,lambda *args:session)
        self.assertEqual(result['reason'],'target_reached')
        self.assertEqual([row['platform_id'] for row in batches],['unrelated','1','2'])
        self.assertEqual(session.scrolls,1)
        self.assertGreaterEqual(self.clock,120)

    async def test_filtering_cannot_report_target_reached_when_scroll_limit_stops_early(self):
        batches=[]
        result=await collect({'platform':'weibo','keyword':'半糖','options':{'max_items':2,'max_scrolls':0}},
            'owned','unused',batches.extend,lambda message:True,
            lambda *args:FakeSession([post('unrelated','普通日常内容'),post('1')]))
        self.assertEqual(result['reason'],'bounded_limit')
        self.assertEqual(len(batches),2)

    async def test_disabled_keyword_filter_counts_all_valid_posts(self):
        session=FakeSession([post('1','普通日常内容'),post('2')]);batches=[]
        result=await collect({'platform':'weibo','keyword':'半糖','options':{
            'max_items':2,'max_scrolls':1,'strict_entity':False}},
            'owned','unused',batches.extend,lambda message:True,lambda *args:session)
        self.assertEqual(result['reason'],'target_reached')
        self.assertEqual(len(batches),2)
        self.assertEqual(session.scrolls,0)

    async def test_unrecognized_page_is_failure_not_empty_success(self):
        with self.assertRaisesRegex(RuntimeError,'未识别'):
            await collect({'platform':'weibo','keyword':'半糖','options':{'max_scrolls':0}},'owned','unused',
                          lambda rows:None,lambda message:True,lambda *args:FakeSession([]))

    async def test_baidu_cannot_fall_back_to_the_cdp_collector(self):
        factory=Mock()
        with self.assertRaisesRegex(ValueError,'原生'):
            await collect({'platform':'baidu','options':{}},'unused','unused',Mock(),Mock(),factory)
        factory.assert_not_called()

    async def test_uncertain_commands_stop_instead_of_retrying(self):
        session=SearchSession('weibo','owned','unused')
        with patch('crawler.safe_session.SafeSession._send',AsyncMock(return_value=None)):
            with self.assertRaises(MediaTransport):
                await session._send('Input.dispatchMouseEvent',{},1,'owned')

    async def test_failed_filter_does_not_silently_collect_with_wrong_options(self):
        session=FakeSession([post()])
        session.find_center=AsyncMock(side_effect=lambda selector,**kwargs: None if 'sDNqBVWH' in selector else {'x':100,'y':100})
        session.real_click=AsyncMock()
        with self.assertRaisesRegex(RuntimeError,'无法确认'):
            await apply_douyin_filters(session,{'sort':2},AsyncMock(),AsyncMock())
        session.real_click.assert_awaited_once()
        session=FakeSession([post()])
        session.find_center=AsyncMock(return_value={'x':100,'y':100})
        session.real_click=AsyncMock()
        await apply_douyin_filters(session,{'sort':2},AsyncMock(),AsyncMock())
        session.real_click.assert_not_awaited()
        self.assertEqual(len(session.payloads),1)

    async def test_delayed_filter_panel_is_read_until_ready_without_replaying_hover_or_click(self):
        session=FakeSession([]);reads=0;clicked=False
        async def find(selector,**kwargs):
            nonlocal reads
            if 'jjU9T0dQ' in selector: return {'x':100,'y':100}
            if 'sDNqBVWH' in selector: return {'x':200,'y':200} if clicked else None
            reads+=1
            return {'x':200,'y':200} if reads>=3 else None
        async def click(*args):
            nonlocal clicked
            clicked=True
        session.find_center=AsyncMock(side_effect=find);session.real_click=AsyncMock(side_effect=click)
        session._session_cmd=AsyncMock(return_value={})
        pause=AsyncMock()
        await apply_douyin_filters(session,{'sort':2},pause,AsyncMock())
        self.assertEqual(reads,3)
        session._session_cmd.assert_awaited_once()
        session.real_click.assert_awaited_once()
        pause.assert_any_await(120)

    async def test_safety_gate_runs_each_requested_filter_once(self):
        session=FakeSession([]);selected=set();current=[''];kinds=[]
        async def find(selector,**kwargs):
            label=kwargs.get('exact_text','')
            if 'sDNqBVWH' in selector: return {'x':100,'y':100} if label in selected else None
            if label: current[0]=label
            return {'x':100,'y':100}
        async def click(*args):selected.add(current[0])
        class Gate:
            async def perform(self,kind,operation):kinds.append(kind);return await operation()
        session.find_center=AsyncMock(side_effect=find);session.real_click=AsyncMock(side_effect=click)
        await apply_douyin_filters(session,{'sort':2,'publish_time':7},AsyncMock(),AsyncMock(),action_guard=Gate())
        self.assertEqual(kinds,['filter','filter'])
        self.assertEqual(selected,{'最新发布','一周内'})
        self.assertEqual(session.real_click.await_count,2)

    async def test_search_and_scroll_both_pass_through_the_action_gate(self):
        session=FakeSession([post('1')]);kinds=[];saved=[]
        async def scroll(*args):
            await FakeSession.wheel_scroll(session,*args)
            session.payloads.append(post('2'))
        session.wheel_scroll=scroll
        class Gate:
            async def perform(self,kind,operation):kinds.append(kind);return await operation()
        await collect({'platform':'weibo','keyword':'半糖','options':{'max_items':2,'max_scrolls':1}},
            'owned','unused',saved.extend,lambda message:True,lambda *args:session,action_guard=Gate())
        self.assertEqual(kinds,['search','scroll'])
        self.assertEqual(len(saved),2)


if __name__=='__main__': unittest.main()
