from itertools import count
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from bs4 import BeautifulSoup
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jd_walk
from jd_review import export, write_json
from jd_review_page import cards


def markup(active):
    return BeautifulSoup('<div class="job-list-container">'+''.join(
        f'<div class="card-area"><div class="job-card-wrap {"active" if active == i else ""}">'
        f'<div class="job-info"><a class="job-name" href="/job_detail/job{i}.html">投放{i}</a>'
        f'</div><span class="boss-name">企业{i}</span></div></div>' for i in (1,2))
        +f'</div><div class="job-detail-box"><div class="job-detail-info">'
        f'<span class="job-name">投放{active}</span></div><a class="op-btn-like" '
        f'ka="popjob_interest_tosign_job{active}">收藏</a><div class="job-detail-body">'
        f'<p class="desc">{"有半糖投放经验" if active == 1 else "广告投放经验"}</p></div></div>', 'html.parser')


class FakeSession:
    def __init__(self, *args):
        self.active = 1
        self.target_gone = False
        self.target_gone_reason = self.stopped = ''
        self.url = 'https://www.zhipin.com/web/geek/jobs'
        self.details = {}
        self.received_at = {}
        self.wheel_scroll = AsyncMock()  # No ack/result; the original wheel API returns None.
        self.viewport_size = AsyncMock(return_value={'width':1000,'height':800})
        self.find_center = AsyncMock(return_value=None)
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def document(self): return markup(self.active)
    async def visible_cards(self, soup, viewport):
        return [{**card, 'center':{'x':200,'y':300+i*180}} for i,card in enumerate(cards(soup))]
    async def real_click(self, x, y): self.active = 2


class WalkRegressionTest(unittest.IsolatedAsyncioTestCase):
    async def test_long_section_of_prior_jobs_is_traversed_without_counting_or_early_exhaustion(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            args=SimpleNamespace(output=folder,target_id='page',target_total=1,max_jobs=1,
                                 max_scrolls=30,excluded_ids={'job1'})
            status={'new_reviewed':0,'clicks':0,'scrolls':0,'reason':''}
            records={}
            client=Mock()
            client.__enter__=Mock(return_value=client);client.__exit__=Mock(return_value=False)
            client.get.return_value.json.return_value=[{'type':'page','id':'page',
                'url':'https://www.zhipin.com/web/geek/jobs'}]
            session=FakeSession()
            original_visible=session.visible_cards
            async def visible(soup, viewport):
                result=await original_visible(soup,viewport)
                return result if status['scrolls'] >= 14 else result[:1]
            session.visible_cards=visible
            session.nearest_unread=AsyncMock(return_value=None)
            session.loaded_frontier_distance=AsyncMock(side_effect=lambda viewport:20000-status['scrolls']*650)
            clock=count(0,30)
            with patch.object(jd_walk,'JobSession',return_value=session), \
                    patch.object(jd_walk,'ensure_background_window'), \
                    patch.dict(jd_walk.os.environ,{'LOCALAPPDATA':directory}), \
                    patch.object(jd_walk.httpx,'Client',return_value=client), \
                    patch.object(jd_walk,'time',SimpleNamespace(monotonic=lambda:next(clock),time=time.time)), \
                    patch.object(sys,'stdout'):
                await jd_walk.run(args,status,records,export,write_json,Mock())
            self.assertEqual(status['reason'],'target_reached')
            self.assertEqual(set(records),{'job2'})
            self.assertEqual(status['new_reviewed'],1)
            self.assertEqual(status['skipped_prior_jobs'],1)
            self.assertEqual(status['scrolls'],14)

    async def test_frontier_uses_final_loaded_card_beyond_current_viewport(self):
        with tempfile.TemporaryDirectory() as directory:
            session=jd_walk.JobSession('page','https://www.zhipin.com/web/geek/jobs',Path(directory))
            session._search_nodes=AsyncMock(return_value=[1,2,3])
            session._box_center=AsyncMock(return_value={'x':200,'y':12000})
            self.assertEqual(await session.loaded_frontier_distance({'height':800}),11250)
            session._box_center.assert_awaited_once_with(3)

    async def test_wheel_without_ack_does_not_abort_walk_and_records_stay_identity_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            args=SimpleNamespace(output=folder,target_id='page',target_total=2,max_jobs=2,max_scrolls=10)
            status={'new_reviewed':0,'clicks':0,'scrolls':0,'reason':''}
            records={}
            client=Mock()
            client.__enter__=Mock(return_value=client)
            client.__exit__=Mock(return_value=False)
            client.get.return_value.json.return_value=[{'type':'page','id':'page',
                'url':'https://www.zhipin.com/web/geek/jobs'}]
            session=FakeSession()
            clock=count(0, 30)
            with patch.object(jd_walk, 'JobSession', return_value=session), \
                    patch.object(jd_walk, 'ensure_background_window'), \
                    patch.dict(jd_walk.os.environ, {'LOCALAPPDATA':directory}), \
                    patch.object(jd_walk.httpx, 'Client', return_value=client), \
                    patch.object(jd_walk, 'time', SimpleNamespace(monotonic=lambda:next(clock),time=time.time)), \
                    patch.object(jd_walk.sys if hasattr(jd_walk,'sys') else sys, 'stdout'):
                await jd_walk.run(args,status,records,export,write_json,Mock())
            self.assertEqual(status['reason'],'target_reached')
            self.assertEqual(len(records),2)
            self.assertEqual([m['keyword'] for m in records['job1']['matches']],['半糖'])
            self.assertEqual(records['job2']['matches'],[])
            session.wheel_scroll.assert_awaited_once()
            session.find_center.assert_not_awaited()
            self.assertEqual(len(json.loads((folder/'reviewed.json').read_text(encoding='utf-8'))),2)

    async def test_current_node_identity_wins_after_virtual_dom_reordering(self):
        with tempfile.TemporaryDirectory() as directory:
            session=jd_walk.JobSession('page','https://www.zhipin.com/web/geek/jobs',Path(directory))
            session._search_nodes=AsyncMock(return_value=[200,100])
            session._box_center=AsyncMock(side_effect=[{'x':200,'y':500},{'x':200,'y':300}])
            session._node_html=AsyncMock(side_effect=[
                '<a href="/job_detail/job2.html">投放2</a>',
                '<a href="/job_detail/job1.html">投放1</a>'])
            visible=await session.visible_cards(markup(1),{'width':1000,'height':800})
            self.assertEqual([c['job_id'] for c in visible],['job1','job2'])

    def test_existing_input_methods_are_reused(self):
        self.assertIs(jd_walk.JobSession.real_click,jd_walk.SafeSession.real_click)
        self.assertIs(jd_walk.JobSession.wheel_scroll,jd_walk.SafeSession.wheel_scroll)

    async def test_nearest_unread_above_viewport_is_not_lost(self):
        with tempfile.TemporaryDirectory() as directory:
            session=jd_walk.JobSession('page','https://www.zhipin.com/web/geek/jobs',Path(directory))
            session._search_nodes=AsyncMock(return_value=[1,2])
            session._node_html=AsyncMock(side_effect=[
                '<a href="/job_detail/job1.html">投放1</a>',
                '<a href="/job_detail/job2.html">投放2</a>'])
            session._box_center=AsyncMock(return_value={'x':200,'y':-300})
            target=await session.nearest_unread(markup(2),{'width':1000,'height':800},{'job2'})
            self.assertEqual(target['job_id'],'job1')
            self.assertLess(target['center']['y'],0)

    async def test_page_scroll_is_targeted_cdp_input_not_system_keyboard(self):
        with tempfile.TemporaryDirectory() as directory:
            session=jd_walk.JobSession('page','https://www.zhipin.com/web/geek/jobs',Path(directory))
            session._session_cmd=AsyncMock()
            await session.page_scroll(True)
            self.assertEqual(session._session_cmd.await_count,2)
            self.assertTrue(all(c.args[0]=='Input.dispatchKeyEvent' for c in session._session_cmd.call_args_list))
            self.assertEqual([c.args[1]['type'] for c in session._session_cmd.call_args_list],['keyDown','keyUp'])

    async def test_one_missing_detail_is_pending_and_next_job_still_saves(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            args=SimpleNamespace(output=folder,target_id='page',target_total=1,max_jobs=1,max_scrolls=10)
            status={'new_reviewed':0,'clicks':0,'scrolls':0,'reason':''}
            records={}
            client=Mock()
            client.__enter__=Mock(return_value=client);client.__exit__=Mock(return_value=False)
            client.get.return_value.json.return_value=[{'type':'page','id':'page','url':'https://www.zhipin.com/web/geek/jobs'}]
            session=FakeSession();session.active=0
            clock=count(0,30)
            with patch.object(jd_walk,'JobSession',return_value=session), \
                    patch.object(jd_walk,'ensure_background_window'), \
                    patch.dict(jd_walk.os.environ,{'LOCALAPPDATA':directory}), \
                    patch.object(jd_walk.httpx,'Client',return_value=client), \
                    patch.object(jd_walk,'time',SimpleNamespace(monotonic=lambda:next(clock),time=time.time)), \
                    patch.object(sys,'stdout'):
                await jd_walk.run(args,status,records,export,write_json,Mock())
            self.assertEqual(status['reason'],'target_reached')
            self.assertEqual(set(records),{'job2'})
            self.assertEqual(status['pending_jobs'][0]['job_id'],'job1')
            self.assertEqual(status['new_reviewed'],1)
