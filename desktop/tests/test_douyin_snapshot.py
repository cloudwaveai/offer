"""Visible cards support normal UI paging; true restrictions still stop all input."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'collector'),str(ROOT/'backend')]
from desktop.media_parsers import parse_dom
from desktop.media_collector import collect, SearchSession, search_url, MediaRisk, MediaTransport, response_matches, search_page_matches
from desktop.media_store import MediaStore
from desktop.media_snapshot import save_visible_task


def card(pid='7706191485348651234', note=True):
    return f'''<div id="waterfall_item_{pid}"><div class="search-result-card">
      <span class="TtoFOFHo">{'图文' if note else '01:20'}</span>
      <div class="d1M9CJkV">海力保险相关公开文案</div>
      <span class="ZZUGohYq">公开作者</span><span class="Dp8LSWfW">· 1天前</span>
      </div></div>'''


class ParsingTest(unittest.TestCase):
    def test_search_from_featured_feed_confirms_only_the_requested_keyword(self):
        url = 'https://www.douyin.com/jingxuan/search/%E7%8E%AF%E5%B9%B3?type=general'
        self.assertTrue(search_page_matches('douyin', url, '环平'))
        self.assertFalse(search_page_matches('douyin', url, '环平保险'))
        self.assertFalse(search_page_matches('douyin', url.replace('/jingxuan/', '/user/'), '环平'))

    def test_real_video_and_note_layouts_keep_their_mixed_page_order(self):
        video=card('7706191485348651235',False).replace('d1M9CJkV','BjLsdJMi').replace('ZZUGohYq','WldPmwm5').replace('Dp8LSWfW','dO8W7uoF')
        rows=parse_dom('douyin',card()+video+card('7706191485348651236'))
        self.assertEqual([row['platform_id'] for row in rows],['7706191485348651234','7706191485348651235','7706191485348651236'])
        self.assertEqual(rows[1]['author'],'公开作者')
        self.assertIn('/video/',rows[1]['source_url'])
        self.assertEqual(rows[1]['published_label'],'1天前')

    def test_visible_cards_have_verified_ids_types_and_no_fabricated_publish_time(self):
        html=card()+card()+card('7706191485348651235',False)+'<div>私信不能成为搜索结果</div>'
        rows=parse_dom('douyin',html)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['source_url'],'https://www.douyin.com/note/7706191485348651234')
        self.assertEqual(rows[1]['source_url'],'https://www.douyin.com/video/7706191485348651235')
        self.assertIsNone(rows[0]['published_at'])
        self.assertEqual(rows[0]['published_label'],'1天前')
        self.assertEqual(rows[0]['content_scope'],'search_card')

    def test_unrecognized_cards_are_not_guessed(self):
        self.assertEqual(parse_dom('douyin',card().replace('d1M9CJkV','new-unknown-class')),[])
        self.assertEqual(parse_dom('douyin',card().replace('waterfall_item_7706191485348651234','waterfall_item_fake')),[])

    def test_capture_excludes_auxiliary_requests_but_keeps_search_variants(self):
        for path in ('/aweme/v1/web/general/search/single/','/aweme/v1/web/general/search/stream/','/aweme/v1/web/search/item/'):
            self.assertTrue(response_matches('douyin','https://www.douyin.com'+path))
        self.assertFalse(response_matches('douyin','https://www.douyin.com/aweme/v1/web/search/sug/'))


class CollectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_home_search_types_into_the_selected_field_then_submits_once(self):
        from desktop.media_collector import submit_douyin_search
        keyword = '环平保险'
        class Page:
            url = 'https://www.douyin.com/jingxuan'
            value = '旧词'
            selected = focused = False
            def __init__(self):
                self.actions = []
            async def html(self):
                return '<main>抖音搜索</main>'
            async def search_form(self):
                return dict(value=self.value, focused=self.focused, selected=self.selected,
                            field={'x': 100, 'y': 20}, button={'x': 200, 'y': 20})
            async def real_click(self, x, y, click_count=1):
                self.actions.append(('click', x, y, click_count))
                if x == 100:
                    self.focused, self.selected = True, click_count == 3
                elif x == 200:
                    self.url = 'https://www.douyin.com/jingxuan/search/' + self.value
            async def _session_cmd(self, method, args):
                self.actions.append((method, args['text']))
                self.value = ('' if self.selected else self.value) + args['text']
                self.selected = False
        page = Page()
        await submit_douyin_search(page, keyword, AsyncMock(), AsyncMock())
        self.assertEqual(page.actions, [('click', 100, 20, 3),
                         *(('Input.insertText', ch) for ch in keyword), ('click', 200, 20, 1)])
        self.assertEqual(page.value, keyword)
        page = Page()
        async def lose_focus(seconds):
            if page.value == '环':
                page.focused = False
        with self.assertRaisesRegex(MediaTransport, '焦点'):
            await submit_douyin_search(page, keyword, lose_focus, AsyncMock())
        self.assertEqual(page.actions, [('click', 100, 20, 3), ('Input.insertText', '环')])

    async def run_capture(self,html,sort=0,after_scroll_html=None,risk=''):
        now=[0]
        async def sleep(seconds): now[0]+=seconds
        session=SearchSession('douyin','native:douyin','electron://douyin')
        session.receive('https://www.douyin.com/aweme/v1/web/general/search/stream/','not json')
        class Fixture:
            payloads=[];target_gone=False;response_problem=session.response_problem
            url=search_url('douyin','海力保险')
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def _session_cmd(self,method,args):
                self.commands.append(method)
                if method!='Page.navigate': raise AssertionError('unexpected page operation')
                return {}
            async def html(self):
                if self.override_html is not None: return self.override_html
                return (after_scroll_html or card('7706191485348651235')) if self.scrolls else html
            async def viewport_size(self): return {'width':1200,'height':800}
            async def wheel_scroll(self,*args): self.scrolls+=1
        fixture=Fixture();fixture.commands=[];fixture.scrolls=0;fixture.risk=risk;fixture.override_html=None;saved=[]
        self.last_fixture=fixture;self.last_saved=saved
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:now[0])),patch('desktop.media_collector.asyncio.sleep',sleep):
            result=await collect({'platform':'douyin','keyword':'海力保险','options':{'max_items':2,'max_scrolls':1,'sort':sort}},
                'native:douyin','electron://douyin',saved.extend,lambda message:True,lambda *args:fixture)
        return result,saved,fixture,now[0]

    async def test_format_compatibility_uses_visible_cards_for_normal_paging_without_api_replay(self):
        result,rows,fixture,elapsed=await self.run_capture(card())
        self.assertEqual(result['reason'],'target_reached')
        self.assertEqual(len(rows),2)
        self.assertEqual(fixture.commands,[])
        self.assertEqual(fixture.scrolls,1)
        self.assertEqual([r['search_step'] for r in rows],[0,1])
        self.assertTrue(all(r['capture_mode']=='visible_card' for r in rows))
        self.assertGreaterEqual(elapsed,120)

    async def test_verification_page_cannot_be_used_as_a_snapshot(self):
        with self.assertRaises(MediaRisk): await self.run_capture('<div>请完成安全验证</div>'+card())

    async def test_search_login_prompt_stops_before_navigation_even_with_saved_account(self):
        with self.assertRaisesRegex(MediaRisk, '登录'):
            await self.run_capture('<div class="douyin_login_new_class">登录后即可搜索更多精彩视频 一键登录</div>')
        self.assertEqual(self.last_fixture.commands, [])

    async def test_unknown_page_does_not_continue_to_requested_filters(self):
        with self.assertRaises(MediaTransport): await self.run_capture('<div>未知页面</div>',sort=2)

    async def test_verification_after_first_scroll_keeps_partial_data_and_stops_input(self):
        with self.assertRaises(MediaRisk):
            await self.run_capture(card(),after_scroll_html='<div>请完成下列验证后继续</div>'+card('7706191485348651235'))
        self.assertEqual(len(self.last_saved),1)
        self.assertEqual(self.last_fixture.scrolls,1)

    async def test_known_restriction_cannot_be_overridden_by_readable_cards(self):
        with self.assertRaises(MediaRisk): await self.run_capture(card(),risk='平台返回访问限制')
        self.assertEqual(self.last_fixture.commands,[])

    async def test_verification_appearing_during_filtering_stops_before_click(self):
        async def guarded_filter(session,options,pause,check):
            session.override_html='<div>请完成验证后继续</div>'+card()
            await check('准备点击抖音筛选项')
            raise AssertionError('must not click after verification')
        with patch('desktop.media_collector.apply_douyin_filters',guarded_filter):
            with self.assertRaises(MediaRisk): await self.run_capture(card(),sort=2)
        self.assertEqual(self.last_fixture.scrolls,0)


class ImportTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store=MediaStore(Path(self.directory.name)/'media.sqlite3')
        task=self.store.enqueue('douyin','海力保险',{'max_items':10,'sort':0,'strict_entity':False})
        self.store.claim();self.store.set_blocked('douyin',True,'搜索响应无法读取，请查看平台页')
        self.store.finish(task['id'],'risk','platform_attention_required','搜索响应无法读取，请查看平台页')
        self.task_id=task['id']

    async def test_import_is_atomic_idempotent_and_keeps_original_stop(self):
        commands=[]
        class Connection:
            def __init__(self,role): assert role=='douyin'
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def command(self,method,args):
                commands.append(method)
                return {'root':{'nodeId':1}} if method=='DOM.getDocument' else {'outerHTML':card()}
        info=AsyncMock(return_value={'url':search_url('douyin','海力保险')})
        result=await save_visible_task(self.task_id,self.store,Connection,info)
        again=self.store.save_visible_snapshot(self.task_id,parse_dom('douyin',card()))
        self.assertEqual(result['id'],again['id'])
        self.assertEqual(result['collected'],1)
        self.assertEqual(commands,['DOM.getDocument','DOM.getOuterHTML'])
        self.assertEqual(self.store.get_task(self.task_id)['status'],'risk')
        self.assertTrue(next(s for s in self.store.sources() if s['platform']=='douyin')['blocked'])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks WHERE status='pending'").fetchone()[0],0)

    async def test_page_identity_changes_reject_import(self):
        with self.assertRaisesRegex(ValueError,'关键词不一致'):
            await save_visible_task(self.task_id,self.store,info_reader=AsyncMock(return_value={'url':search_url('douyin','其他关键词')}))
        self.assertEqual(self.store.posts('douyin')['total'],0)

    async def test_ingest_failure_rolls_back_the_entire_import(self):
        with patch.object(self.store,'ingest',side_effect=RuntimeError('database error')):
            with self.assertRaises(RuntimeError): self.store.save_visible_snapshot(self.task_id,parse_dom('douyin',card()))
        self.assertEqual(self.store.tasks('douyin')['total'],1)
        self.assertEqual(self.store.posts('douyin')['total'],0)


if __name__=='__main__': unittest.main()
