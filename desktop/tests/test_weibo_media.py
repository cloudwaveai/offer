import unittest
import copy
import base64
import json
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from desktop.media_parsers import parse_response


class WeiboMediaParseTest(unittest.TestCase):
    def test_picture_order_and_default_video_cover_are_retained_without_promoting_original_urls(self):
        response = {'data': {'cards': [{'mblog': {'id': '123', 'text': '正文', 'user': {},
            'pics': [{'pid': 'first', 'url': 'https://wx1.sinaimg.cn/orj360/a.jpg',
                      'large': {'url': 'https://wx1.sinaimg.cn/large/a.jpg'}},
                     {'pid': 'second', 'url': 'https://wx1.sinaimg.cn/orj360/b.jpg'}],
            'page_info': {'type': 'video', 'page_pic': {'url': 'https://wx1.sinaimg.cn/orj360/cover.jpg'}}}}]}}
        row = parse_response('weibo', response)[0]
        self.assertEqual(row['content'], '正文')
        self.assertEqual([item['kind'] for item in row['media']], ['image', 'image', 'video_preview'])
        self.assertEqual(row['media'][0]['urls'][0], 'https://wx1.sinaimg.cn/orj360/a.jpg')
        self.assertEqual(row['media'][1]['order'], 1)
        self.assertEqual(row['media'][2]['urls'], ['https://wx1.sinaimg.cn/orj360/cover.jpg'])
        self.assertTrue(all('stream_url' not in item for item in row['media']))

    def test_old_posts_without_media_remain_readable(self):
        row = parse_response('weibo', {'data': {'cards': [{'mblog': {'id': 'old', 'text': '正文'}}]}})[0]
        self.assertEqual(row.get('media', []), [])

    def test_malformed_pictures_do_not_discard_the_post_and_external_urls_are_not_archived(self):
        for pics in ({'unexpected':'shape'}, [None, {'url':'https://untrusted.example/a.png'}, {'url':'javascript:alert(1)'}]):
            row=parse_response('weibo',{'data':{'cards':[{'mblog':{'id':'123','text':'保留正文','pics':pics}}]}})[0]
            self.assertEqual(row['content'],'保留正文')
            self.assertEqual(row['media'],[])

    def test_nested_duplicate_and_bad_cards_do_not_drop_other_valid_picture_posts(self):
        good={'id':'123','text':'有效图文','pics':[{'url':'https://wx1.sinaimg.cn/a.png'}]}
        rows=parse_response('weibo',{'data':{'cards':[None,{'mblog':{'id':'bad','comments_count':'not-a-count'}},
            {'card_group':[{'mblog':good},{'mblog':good}]}]}})
        self.assertEqual([row['platform_id'] for row in rows],['123'])
        self.assertEqual(rows[0]['content'],'有效图文')
        self.assertEqual(rows[0]['media'][0]['urls'],['https://wx1.sinaimg.cn/a.png'])


class WeiboReceiveSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_response_and_full_pending_batch_report_a_stop_instead_of_losing_another_batch_silently(self):
        from desktop.media_collector import SearchSession
        session=SearchSession('weibo','native:weibo','electron://weibo')
        session.receive('https://m.weibo.cn/api/container/getIndex','{invalid json')
        self.assertTrue(session.transport_problem);self.assertEqual(session.payloads,[])
        session=SearchSession('weibo','native:weibo','electron://weibo')
        session.payloads=[{'platform_id':str(n),'content':'已有正文'} for n in range(1000)]
        session.receive('https://m.weibo.cn/api/container/getIndex',json.dumps({'data':{'cards':[{'mblog':{'id':'1001','text':'超出接收缓冲'}}]}}))
        self.assertIn('上限',session.risk);self.assertEqual(len(session.payloads),1000)
        self.assertNotIn('1001',{row['platform_id'] for row in session.payloads})
        refused=SearchSession('weibo','native:weibo','electron://weibo')
        refused.receive('https://m.weibo.cn/api/container/getIndex',json.dumps({'code':429,'data':{'cards':[]}}))
        self.assertIn('拒绝',refused.risk);self.assertEqual(refused.payloads,[])

    async def test_received_text_keeps_picture_references_separate_from_image_bytes_and_marks_bad_body_as_failure(self):
        from desktop.media_collector import SearchSession
        session=SearchSession('weibo','native:weibo','electron://weibo')
        payload={'data':{'cards':[{'mblog':{'id':'123','text':'搜索正文',
            'pics':[{'url':'https://wx1.sinaimg.cn/orj360/abcdef0123456789abcdef.jpg'}]}}]}}
        session._session_cmd=AsyncMock(return_value={'body':base64.b64encode(json.dumps(payload).encode()).decode(),'base64Encoded':True})
        await session._fetch_body('request-1','https://m.weibo.cn/api/container/getIndex')
        self.assertEqual(session.payloads[0]['content'],'搜索正文')
        self.assertEqual(session.payloads[0]['media'][0]['urls'],['https://wx1.sinaimg.cn/orj360/abcdef0123456789abcdef.jpg'])
        self.assertNotIn('asset_id',session.payloads[0]['media'][0])
        session._session_cmd.assert_awaited_once_with('Network.getResponseBody',{'requestId':'request-1'})
        session._session_cmd=AsyncMock(side_effect=TimeoutError())
        await session._fetch_body('request-2','https://m.weibo.cn/api/container/getIndex')
        self.assertTrue(session.transport_problem);self.assertEqual(len(session.payloads),1)

    async def test_navigation_and_http_restrictions_from_the_owned_session_stop_collection_but_other_sessions_do_not(self):
        from desktop.media_collector import SearchSession
        session=SearchSession('weibo','native:weibo','electron://weibo');session._session_id='owned'
        session._dispatch_event({'sessionId':'other','method':'Page.frameNavigated','params':{'frame':{'url':'https://evil.example/'}}})
        self.assertEqual(session.url,'')
        session._dispatch_event({'sessionId':'owned','method':'Page.frameNavigated','params':{'frame':{'url':'https://m.weibo.cn/p/index'}}})
        self.assertEqual(session.url,'https://m.weibo.cn/p/index')
        session._dispatch_event({'sessionId':'owned','method':'Page.navigatedWithinDocument','params':{'url':'https://m.weibo.cn/p/index?next=1'}})
        self.assertEqual(session.url,'https://m.weibo.cn/p/index?next=1')
        session._dispatch_event({'sessionId':'owned','method':'Network.responseReceived','params':{'requestId':'blocked',
            'response':{'url':'https://m.weibo.cn/api/container/getIndex','status':429,'mimeType':'application/json'}}})
        self.assertTrue(session.risk);self.assertEqual(session.payloads,[])

    async def test_page_read_uses_the_current_document_and_does_not_treat_empty_or_missing_content_as_ready(self):
        from desktop.media_collector import SearchSession
        session=SearchSession('weibo','native:weibo','electron://weibo')
        calls=[]
        async def command(method,args,**kwargs):
            calls.append((method,args))
            return {'root':{'nodeId':17}} if method=='DOM.getDocument' else {'outerHTML':'<html><img src="received.png">正文</html>'}
        session._session_cmd=command
        self.assertIn('received.png',await session.html())
        self.assertEqual(calls,[('DOM.getDocument',{'depth':0}),('DOM.getOuterHTML',{'nodeId':17})])
        session._session_cmd=AsyncMock(return_value={})
        with self.assertRaisesRegex(RuntimeError,'尚未就绪'):await session.html()
        session._session_cmd=AsyncMock(side_effect=[{'root':{'nodeId':18}},{'outerHTML':''}])
        with self.assertRaisesRegex(RuntimeError,'无法读取'):await session.html()


class WeiboLazyImageTest(unittest.IsolatedAsyncioTestCase):
    async def target_with_missing_image(self, guard=None):
        from desktop.tests.test_media import FakeSession
        from desktop.media_collector import collect
        row={'platform_id':'123','content':'已完成的正文','source_url':'https://m.weibo.cn/detail/123',
             'media':[{'kind':'image','order':0,'urls':['https://wx1.sinaimg.cn/a.png']}]}
        session=FakeSession([row]);clock=[0];batches=[]
        class Native:
            async def command(self,method,args):
                return {'items':[{'url':url,'status':'not_received'} for url in args.get('urls',[])]}
        session._native=Native()
        async def sleep(seconds):clock[0]+=seconds
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:clock[0])),patch('desktop.media_collector.asyncio.sleep',sleep):
            result=await collect({'platform':'weibo','keyword':'关键词','options':{'max_items':1,'max_scrolls':9,'strict_entity':False}},
                'native:weibo','electron://weibo',lambda rows:batches.append(copy.deepcopy(rows)),lambda *_:True,
                lambda *_:session,action_guard=guard)
        return result,session,batches

    async def test_missing_image_gets_one_tail_browse_not_repeated_collection_rounds(self):
        result,session,batches=await self.target_with_missing_image()
        self.assertEqual(result['reason'],'target_reached')
        self.assertEqual(session.scrolls,1)
        self.assertEqual({row['platform_id'] for batch in batches for row in batch},{'123'})
        self.assertEqual(batches[-1][0]['media'][0]['status'],'not_received')

    async def test_tail_image_budget_exhaustion_does_not_turn_completed_text_into_paused_collection(self):
        from desktop.media_safety import SafetyPause
        kinds=[]
        class Guard:
            async def perform(self,kind,operation):
                kinds.append(kind)
                if kind=='scroll':raise SafetyPause('hourly_budget','已达到小时预算')
                return await operation()
        result,session,batches=await self.target_with_missing_image(Guard())
        self.assertEqual(result['reason'],'target_reached')
        self.assertEqual(session.scrolls,0)
        self.assertEqual(kinds,['search','scroll'])
        self.assertEqual(batches[-1][0]['content'],'已完成的正文')

    async def test_last_local_receive_pass_saves_a_late_image_without_adding_a_scroll(self):
        from desktop.tests.test_media import FakeSession
        from desktop.media_collector import collect
        clock=0;batches=[]
        row={'platform_id':'123','content':'正文','source_url':'https://m.weibo.cn/detail/123',
             'media':[{'kind':'image','order':0,'urls':['https://wx1.sinaimg.cn/a.png']}]}
        session=FakeSession([row])
        class Native:
            async def command(self,method,args):
                return {'items':[{'url':url,'status':'saved' if clock>=120.5 else 'not_received',
                    'asset_id':'a'*64+'.png','mime':'image/png','byte_length':10} for url in args.get('urls',[])]}
        session._native=Native()
        async def sleep(seconds):
            nonlocal clock
            clock+=seconds
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:clock)),patch('desktop.media_collector.asyncio.sleep',sleep):
            result=await collect({'platform':'weibo','keyword':'关键词','options':{'max_items':20,'max_scrolls':0,'strict_entity':False}},
                'native:weibo','electron://weibo',lambda rows:batches.append(copy.deepcopy(rows)),lambda *_:True,lambda *_:session)
        self.assertEqual(result['reason'],'bounded_limit');self.assertEqual(session.scrolls,0)
        self.assertEqual(batches[-1][0]['media'][0]['status'],'saved')

    async def test_text_target_allows_one_tail_browse_to_save_an_image_without_collecting_extra_posts(self):
        from desktop.tests.test_media import FakeSession
        from desktop.media_collector import collect
        row={'platform_id':'123','content':'先保存的正文','source_url':'https://m.weibo.cn/detail/123',
             'media':[{'kind':'image','order':0,'urls':['https://wx1.sinaimg.cn/a.png']}]}
        class Session(FakeSession):
            async def wheel_scroll(self,*args):
                await super().wheel_scroll(*args)
                self.payloads.append({'platform_id':'456','content':'超出目标的新正文','source_url':'https://m.weibo.cn/detail/456'})
        session=Session([row]);clock=0;batches=[]
        class Native:
            async def command(self,method,args):
                return {'items':[{'url':url,'status':'saved' if session.scrolls else 'not_received',
                    'asset_id':'a'*64+'.png','mime':'image/png','byte_length':10} for url in args.get('urls',[])]}
        session._native=Native()
        async def sleep(seconds):
            nonlocal clock
            clock+=seconds
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:clock)),patch('desktop.media_collector.asyncio.sleep',sleep):
            result=await collect({'platform':'weibo','keyword':'关键词','options':{'max_items':1,'max_scrolls':1,'strict_entity':False}},
                'native:weibo','electron://weibo',lambda rows:batches.append(copy.deepcopy(rows)),lambda *_:True,lambda *_:session)
        self.assertEqual(result['reason'],'target_reached')
        self.assertEqual(session.scrolls,1)
        self.assertEqual(batches[-1][0]['media'][0]['status'],'saved')
        self.assertEqual({row['platform_id'] for batch in batches for row in batch},{'123'})

    async def test_tail_pass_keeps_trying_both_normal_images_and_default_video_covers(self):
        from desktop.tests.test_media import FakeSession
        from desktop.media_collector import collect
        rows=[{'platform_id':str(n),'content':'正文','source_url':f'https://m.weibo.cn/detail/{n}',
               'media':[{'kind':kind,'order':0,'urls':[f'https://wx1.sinaimg.cn/{n}.png']}]} for n,kind in
              ((123,'image'),(456,'video_preview'))]
        session=FakeSession(rows);clock=[0];batches=[]
        class Native:
            async def command(self,method,args):
                return {'items':[{'url':url,'status':'saved' if session.scrolls else 'not_received',
                    'asset_id':'a'*64+'.png','mime':'image/png','byte_length':10} for url in args.get('urls',[])]}
        session._native=Native()
        async def sleep(seconds):clock[0]+=seconds
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:clock[0])),patch('desktop.media_collector.asyncio.sleep',sleep):
            result=await collect({'platform':'weibo','keyword':'关键词','options':{'max_items':2,'max_scrolls':9,'strict_entity':False}},
                'native:weibo','electron://weibo',lambda batch:batches.append(copy.deepcopy(batch)),lambda *_:True,lambda *_:session)
        self.assertEqual(result['reason'],'target_reached');self.assertEqual(session.scrolls,1)
        final={row['platform_id']:row for batch in batches for row in batch}
        self.assertEqual(set(final),{'123','456'})
        self.assertEqual({row['media'][0]['kind'] for row in final.values()},{'image','video_preview'})
        self.assertTrue(all(row['media'][0]['status']=='saved' for row in final.values()))

    async def test_an_image_loaded_by_a_later_scroll_updates_the_existing_post_without_refetching(self):
        from desktop.tests.test_media import FakeSession
        from desktop.media_collector import collect
        asset='a'*64+'.png'
        calls=[];batches=[];clock=0
        row={'platform_id':'123','content':'正文','source_url':'https://m.weibo.cn/detail/123',
             'media':[{'kind':'image','order':0,'urls':['https://wx1.sinaimg.cn/a.png']}]}
        session=FakeSession([row])
        class Native:
            async def command(self,method,args):
                self_test.assertEqual(method,'Offer.mediaAssets');calls.append(args)
                return {'items':[{'url':args['urls'][0],'status':'saved' if session.scrolls else 'not_received',
                                  'asset_id':asset,'mime':'image/png','byte_length':10}]}
        self_test=self;session._native=Native()
        async def sleep(seconds):
            nonlocal clock
            clock+=seconds
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:clock)),patch('desktop.media_collector.asyncio.sleep',sleep):
            await collect({'platform':'weibo','keyword':'关键词','options':{'max_items':20,'max_scrolls':2,'strict_entity':False}},
                          'native:weibo','electron://weibo',lambda rows:batches.append(copy.deepcopy(rows)),lambda *_:True,lambda *_:session)
        self.assertEqual(len(calls),3)
        self.assertEqual(calls[1]['image_post_id'],'123')
        self.assertEqual(batches[0][0]['media'][0]['status'],'not_received')
        self.assertEqual(batches[1][0]['media'][0]['asset_id'],asset)
        self.assertTrue(all(batch[0]['platform_id']=='123' for batch in batches))
