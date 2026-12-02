"""Preserve observed content and use real next-page links without new website requests in tests."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'collector')]
from desktop.media_parsers import parse_response, parse_dom
from desktop.media_collector import advance_results, collect, search_url, MediaTransport
from desktop.media_store import MediaStore


class ContentCompletenessTest(unittest.TestCase):
    def test_weibo_response_long_text_keeps_keyword_beyond_preview_and_html_entities(self):
        payload={'data':{'cards':[{'mblog':{'id':'001','text':'很短的搜索摘要', 'isLongText':True,
                 'longText':{'longTextContent':'完整内容<br>提到半糖 &amp; 环平'}}}]}}
        rows=parse_response('weibo',payload)
        self.assertEqual(rows[0]['platform_id'],'001')
        self.assertEqual(rows[0]['content'],'完整内容\n提到半糖 & 环平')
        self.assertEqual(rows[0]['content_scope'],'full_post')
        with tempfile.TemporaryDirectory(prefix='offer-media-fulltext-') as temporary:
            store=MediaStore(Path(temporary)/'media.sqlite3')
            task=store.enqueue('weibo','半糖',{'strict_entity':True});store.claim()
            store.ingest(task['id'],rows)
            self.assertEqual(store.posts('weibo')['total'],1)
            saved=store.post(1)
            self.assertEqual(saved['content'],rows[0]['content'])
            self.assertEqual(saved['data']['content_scope'],'full_post')

    def test_unexpanded_long_post_is_marked_as_excerpt_without_fabricating_full_text(self):
        for long_text in (None,'unexpected',{'longTextContent':' '}):
            rows=parse_response('weibo',{'data':{'cards':[{'mblog':{
                'id':'2','text':'半糖摘要……','isLongText':True,'longText':long_text}}]}})
            self.assertEqual(rows[0]['content'],'半糖摘要……')
            self.assertEqual(rows[0]['content_scope'],'search_excerpt')

    def test_toutiao_records_are_snippets_and_links_must_belong_to_the_platform(self):
        rows=parse_response('toutiao',{'data':[{'group_id':'123','title':'半糖报道','abstract':'摘要'}]})
        self.assertEqual(rows[0]['content_scope'],'search_snippet')
        rows=parse_dom('toutiao','''<article><a href="https://www.toutiao.com/article/123/">半糖报道</a><div class="summary">摘要</div></article>
            <a href="https://evil.example/path/toutiao.com/article/456/">假域名</a>
            <a href="https://toutiao.com.evil.example/article/789/">假后缀</a>''')
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['platform_id'],'123')
        self.assertEqual(rows[0]['content_scope'],'search_snippet')


class ToutiaoPaginationTest(unittest.IsolatedAsyncioTestCase):
    def session(self):
        return SimpleNamespace(url=search_url('toutiao','半糖'),
            viewport_size=AsyncMock(return_value={'width':1200,'height':800}),
            find_center=AsyncMock(return_value={'x':80,'y':700}),real_click=AsyncMock(),wheel_scroll=AsyncMock(),
            _session_cmd=AsyncMock(return_value={}))

    async def test_observed_visible_next_link_is_clicked_once_without_fabricated_navigation(self):
        session=self.session()
        html=BeautifulSoup('<a href="/search?keyword=半糖&amp;offset=10">下一页 &gt;</a>','html.parser')
        self.assertEqual(await advance_results(session,'toutiao',html,'半糖'),'next_page')
        session._session_cmd.assert_not_awaited()
        session.real_click.assert_awaited_once_with(80,700)
        session.wheel_scroll.assert_not_called()
        self.assertEqual(session.find_center.await_count,2)
        self.assertEqual(session.pending_pagination_cursor,{'offset':['10']})

    async def test_unrelated_disabled_identical_and_backward_links_are_never_followed(self):
        cases=[
            '<a href="https://other.example/search?keyword=半糖">下一页</a>',
            '<a href="/search?keyword=环平&amp;offset=10">下一页</a>',
            '<a href="/search?source=input&amp;keyword=半糖&amp;dvpf=pc#page">下一页</a>',
            '<a aria-disabled="true" href="/search?keyword=半糖&amp;offset=10">下一页</a>',
            '<a href="/search?keyword=半糖&amp;page_num=-1">下一页</a>',
            '<a href="/search?keyword=半糖&amp;page_num=0">下一页</a>',
        ]
        for content in cases:
            session=self.session()
            self.assertEqual(await advance_results(session,'toutiao',BeautifulSoup(content,'html.parser'),'半糖'),'scroll')
            session.real_click.assert_not_called()
            session._session_cmd.assert_not_awaited()
            session.wheel_scroll.assert_awaited_once()
        for center in (None,{'x':10,'y':900}):
            session=self.session();session.find_center.return_value=center
            await advance_results(session,'toutiao',BeautifulSoup('<a href="/search?keyword=半糖&amp;offset=10">下一页</a>','html.parser'),'半糖')
            session.real_click.assert_not_called()
            session._session_cmd.assert_not_awaited()
            session.find_center.assert_awaited_once()
            session.wheel_scroll.assert_awaited_once()
            self.assertFalse(hasattr(session,'pending_pagination_cursor'))

    async def test_observed_legacy_link_is_clicked_without_rewriting_its_site_parameters(self):
        session=self.session()
        await advance_results(session,'toutiao',BeautifulSoup('<a href="http://so.toutiao.com/search?keyword=半糖&amp;page_num=1&amp;search_id=observed">下一页</a>','html.parser'),'半糖')
        session._session_cmd.assert_not_awaited()
        session.real_click.assert_awaited_once()
        self.assertIn('http://so.toutiao.com/search?',session.find_center.call_args.args[0])
        self.assertEqual(session.pending_pagination_cursor,{'page_num':['1']})

    async def test_uncertain_click_is_not_retried_or_followed_by_scroll(self):
        session=self.session();session.real_click.side_effect=MediaTransport('missing acknowledgement')
        with self.assertRaises(MediaTransport):
            await advance_results(session,'toutiao',BeautifulSoup('<a href="/search?keyword=半糖&amp;offset=10">下一页</a>','html.parser'),'半糖')
        session.real_click.assert_awaited_once();session.wheel_scroll.assert_not_called()
        session._session_cmd.assert_not_awaited()

    async def test_target_is_rechecked_after_safety_wait_and_disappeared_target_is_not_clicked(self):
        session=self.session();session.find_center.side_effect=[{'x':80,'y':700},None]
        async def perform(kind,operation):return await operation()
        with self.assertRaisesRegex(MediaTransport,'按钮已变化或被遮挡'):
            await advance_results(session,'toutiao',BeautifulSoup('<a href="/search?keyword=半糖&amp;offset=10">下一页</a>','html.parser'),'半糖',perform)
        session.real_click.assert_not_awaited();session.wheel_scroll.assert_not_awaited()

    async def test_acknowledged_navigation_without_page_progress_is_not_repeated(self):
        class Session:
            target_gone=False;risk='';url='';payloads=[];navigations=0
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def _session_cmd(self,method,params):
                self.navigations+=1
                if not self.url: self.url=params['url']
                return {}
            async def html(self):
                return '<article><a href="https://www.toutiao.com/article/100/">半糖报道</a></article><a href="/search?keyword=半糖&amp;offset=10">下一页</a>'
            async def find_center(self,*args,**kwargs): return {'x':80,'y':700}
            async def viewport_size(self): return {'width':1200,'height':800}
            async def real_click(self,*args): pass
        session=Session();saved=[];clock=[0]
        async def sleep(seconds): clock[0]+=seconds
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:clock[0])),patch('desktop.media_collector.asyncio.sleep',sleep):
            with self.assertRaisesRegex(MediaTransport,'下一页尚未确认'):
                await collect({'platform':'toutiao','keyword':'半糖','options':{'max_items':10,'max_scrolls':9}},
                    'native:toutiao','electron://toutiao',saved.extend,lambda message:True,lambda *args:session)
        self.assertEqual(session.navigations,1)
        self.assertEqual(len(saved),1)

    async def test_collector_saves_both_pages_with_original_pacing_and_stops_at_limit(self):
        class Session:
            target_gone=False;target_gone_reason='';risk='';url='';payloads=[];page=0;clicks=0;scrolls=0;navigations=0
            async def __aenter__(self): return self
            async def __aexit__(self,*_args): pass
            async def _session_cmd(self,method,params):
                self.url=params['url'];self.navigations+=1
                if 'offset=10' in self.url: self.page=1
                return {}
            async def html(self):
                return f'<article><a href="https://www.toutiao.com/article/{100+self.page}/">半糖第{self.page+1}页</a></article><a href="/search?keyword=半糖&amp;offset=10">下一页</a>'
            async def viewport_size(self): return {'width':1200,'height':800}
            async def find_center(self,*_args,**_kwargs): return {'x':80,'y':700}
            async def real_click(self,*_args): self.clicks+=1;self.page=1;self.url=search_url('toutiao','半糖')+'&offset=10'
            async def wheel_scroll(self,*_args): self.scrolls+=1
        now=[0]
        async def sleep(seconds): now[0]+=seconds
        session=Session();saved=[]
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:now[0])), \
                patch('desktop.media_collector.asyncio.sleep',sleep):
            result=await collect({'platform':'toutiao','keyword':'半糖','options':{'max_items':2,'max_scrolls':1}},
                'native:toutiao','electron://toutiao',saved.extend,lambda _message:True,lambda *_args:session)
        self.assertEqual(result['reason'],'target_reached')
        self.assertEqual([row['platform_id'] for row in saved],['100','101'])
        self.assertEqual(session.navigations,1);self.assertEqual(session.clicks,1);self.assertEqual(session.scrolls,0)
        self.assertGreaterEqual(now[0],120)

    async def test_authenticated_empty_next_page_stops_without_claiming_login_expired(self):
        class Session:
            target_gone=False;risk='';url='';payloads=[];page=0;clicks=0
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def _session_cmd(self,method,params): self.url=params['url'];return {}
            async def html(self):
                if self.page: return '<div>退出登录 登录后内容更精彩</div>'
                return '<article><a href="https://www.toutiao.com/article/100/">半糖报道</a></article><a href="/search?keyword=半糖&amp;offset=10">下一页</a>'
            async def find_center(self,*args,**kwargs): return {'x':80,'y':700}
            async def viewport_size(self): return {'width':1200,'height':800}
            async def real_click(self,*args):
                self.clicks+=1;self.page=1;self.url=search_url('toutiao','半糖')+'&offset=10'
        clock=[0];session=Session();saved=[]
        async def sleep(seconds): clock[0]+=seconds
        with patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:clock[0])),patch('desktop.media_collector.asyncio.sleep',sleep):
            with self.assertRaisesRegex(MediaTransport,'下一页已打开但未识别到搜索结果'):
                await collect({'platform':'toutiao','keyword':'半糖','options':{'max_items':10,'max_scrolls':9}},
                    'native:toutiao','electron://toutiao',saved.extend,lambda message:True,lambda *args:session)
        self.assertEqual(session.clicks,1)
        self.assertEqual(len(saved),1)


if __name__=='__main__': unittest.main()
