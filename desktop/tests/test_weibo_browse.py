"""Owned-page scrolling contracts; no live website or business database access."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bs4 import BeautifulSoup

from desktop.media_collector import advance_results, collect, MediaTransport, MediaPaused, MediaRisk, search_url


class LoadedPage:
    def __init__(self, *, top=0, total=5376, stall=False, load_after=None):
        self.url = search_url('weibo', '叮咚保险')
        self.top, self.total, self.height = top, total, 726
        self.stall, self.load_after = stall, load_after
        self.container = 1
        self.payloads, self.wheels = [], []
        self.risk, self.target_gone = '', False

    async def _session_cmd(self, method, args):
        assert method == 'Page.getLayoutMetrics'
        return {'cssVisualViewport': {'clientWidth': 938, 'clientHeight': self.height},
                'scrollState': {'containerId': self.container, 'top': self.top,
                                'height': self.height, 'total': self.total,
                                'atEnd': self.top + self.height >= self.total - 6}}

    async def viewport_size(self):
        self.last_viewport = await self._session_cmd('Page.getLayoutMetrics', {})
        return {'width': 938, 'height': self.height}

    async def wheel_scroll(self, x, y, delta):
        self.wheels.append((x, y, delta))
        if not self.stall:
            self.top = min(self.total - self.height, self.top + delta)
        if self.load_after == len(self.wheels) or self.top + self.height >= self.total:
            self.total += 3000
            self.payloads.append({'platform_id': 'next-batch'})


class WeiboBrowseTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        sleep = patch('asyncio.sleep', new_callable=AsyncMock)
        sleep.start()
        self.addCleanup(sleep.stop)
        self.html = BeautifulSoup('<html>微博搜索结果</html>', 'html.parser')
        self.actions = []

    async def perform(self, kind, operation):
        self.actions.append(kind)
        return await operation()

    async def advance(self, session):
        return await advance_results(session, 'weibo', self.html, '叮咚保险', self.perform)

    async def test_long_first_batch_is_browsed_in_small_segments_until_one_new_batch(self):
        session = LoadedPage()
        self.assertEqual(await self.advance(session), 'scroll')
        self.assertTrue(session.payloads, 'must reach the loaded-list boundary to trigger the next batch')
        self.assertGreater(len(session.wheels), 5)
        self.assertTrue(all(0 < delta <= 160 for _, _, delta in session.wheels))
        self.assertEqual(self.actions, ['scroll'])
        self.assertEqual(len(session.payloads), 1)

    async def test_new_batch_observed_before_bottom_ends_the_browse_immediately(self):
        session = LoadedPage(load_after=4)
        await self.advance(session)
        self.assertEqual(len(session.wheels), 4)
        self.assertEqual(len(session.payloads), 1)

    async def test_acknowledged_but_stalled_input_is_not_replayed(self):
        session = LoadedPage(stall=True)
        with self.assertRaises(MediaTransport):
            await self.advance(session)
        self.assertEqual(len(session.wheels), 1)

    async def test_changed_scroll_container_stops_before_another_input(self):
        session = LoadedPage()
        original = session.wheel_scroll
        async def change(*args):
            await original(*args)
            session.container = 2
        session.wheel_scroll = change
        with self.assertRaises(MediaTransport):
            await self.advance(session)
        self.assertEqual(len(session.wheels), 1)

    async def test_existing_bottom_does_not_send_another_scroll_or_reserve_an_action(self):
        session = LoadedPage(top=4650)
        self.assertEqual(await self.advance(session), 'no_more_results')
        self.assertEqual(session.wheels, [])
        self.assertEqual(self.actions, [])

    async def test_near_bottom_tolerance_does_not_skip_the_final_scroll_that_loads_more(self):
        session=LoadedPage(top=4647)
        self.assertEqual(await self.advance(session),'scroll')
        self.assertEqual(len(session.payloads),1)
        self.assertEqual(len(session.wheels),1)
        self.assertEqual(session.wheels[0][2],3)

    async def test_visible_ranges_are_saved_during_browsing_not_only_at_the_end(self):
        session = LoadedPage()
        positions = []
        async def save(): positions.append(session.top)
        await advance_results(session, 'weibo', self.html, '叮咚保险', self.perform, on_view=save)
        self.assertGreater(len(positions), 5)
        self.assertLess(positions[0], 726)
        self.assertTrue(all(b - a <= 726 for a, b in zip(positions, positions[1:])))

    async def test_pause_and_verification_stop_before_another_segment(self):
        for error in (MediaPaused('暂停'), MediaRisk('验证')):
            session = LoadedPage()
            async def check(_message):
                if session.wheels: raise error
            with self.assertRaises(type(error)):
                await advance_results(session, 'weibo', self.html, '叮咚保险', self.perform, check=check)
            self.assertEqual(len(session.wheels), 1)

    async def test_changed_keyword_after_budget_wait_sends_no_input(self):
        session = LoadedPage()
        async def perform(_kind, operation):
            session.url = search_url('weibo', '其他词')
            return await operation()
        with self.assertRaises(MediaRisk): await self.advance_with_perform(session, perform)
        self.assertEqual(session.wheels, [])

    async def advance_with_perform(self, session, perform):
        return await advance_results(session, 'weibo', self.html, '叮咚保险', perform)

    async def test_invalid_metrics_and_unknown_acknowledgement_do_not_get_retried(self):
        session = LoadedPage()
        session._session_cmd = AsyncMock(return_value={})
        with self.assertRaises(MediaTransport): await self.advance(session)
        self.assertEqual(session.wheels, [])
        session = LoadedPage()
        session.wheel_scroll = AsyncMock(side_effect=MediaTransport('应答丢失'))
        with self.assertRaises(MediaTransport): await self.advance(session)
        session.wheel_scroll.assert_awaited_once()

    async def test_browse_distance_limit_stops_an_unbounded_loaded_page(self):
        session = LoadedPage(total=100000)
        with self.assertRaisesRegex(MediaTransport, '上限'): await self.advance(session)
        self.assertEqual(len(session.wheels), 120)

    async def test_browse_time_limit_stops_without_sending_more_input(self):
        session = LoadedPage()
        with patch('desktop.weibo_browse.time.monotonic', side_effect=[0, 91]):
            with self.assertRaisesRegex(MediaTransport, '时间上限'): await self.advance(session)
        self.assertEqual(session.wheels, [])

    async def test_tail_browse_has_soft_time_and_distance_limits(self):
        from desktop.weibo_browse import finish_loaded_media
        session=LoadedPage(total=100000);clock=[0]
        async def pause(seconds):clock[0]+=31
        with patch('desktop.weibo_browse.time.monotonic',lambda:clock[0]):
            result=await finish_loaded_media(session,'叮咚保险',self.perform,None,pause,None,lambda:True)
        self.assertEqual(result,'browse_limit');self.assertEqual(len(session.wheels),1)
        session=LoadedPage(total=100000)
        result=await finish_loaded_media(session,'叮咚保险',self.perform,None,AsyncMock(),None,lambda:True)
        self.assertEqual(result,'browse_limit');self.assertEqual(len(session.wheels),80)

    async def test_tail_stops_early_when_visible_media_have_been_saved(self):
        from desktop.weibo_browse import finish_loaded_media
        session=LoadedPage(total=100000);pending=[True];positions=[]
        async def save():pending[0]=False;positions.append(session.top)
        result=await finish_loaded_media(session,'叮咚保险',self.perform,None,AsyncMock(),save,lambda:pending[0])
        self.assertEqual(result,'images_saved')
        self.assertEqual(len(positions),1)
        self.assertLess(len(session.wheels),10)
        previous=len(session.wheels)
        result=await finish_loaded_media(session,'叮咚保险',self.perform,None,AsyncMock(),save,lambda:False)
        self.assertEqual(result,'images_saved');self.assertEqual(len(session.wheels),previous)

    async def test_tail_does_not_suppress_platform_pause_or_verification(self):
        from desktop.weibo_browse import finish_loaded_media
        from desktop.media_safety import SafetyPause
        for error in (SafetyPause('platform_paused','已暂停'),MediaRisk('验证')):
            session=LoadedPage()
            async def perform(_kind,_operation):raise error
            with self.assertRaises(type(error)):
                await finish_loaded_media(session,'叮咚保险',perform,None,AsyncMock(),None,lambda:True)
            self.assertEqual(session.wheels,[])


class WeiboFeedIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_fifty_distinct_posts_are_persisted_across_batches_with_real_action_budget(self):
        from desktop.media_store import MediaStore
        from desktop.media_safety import ActionGate

        def rows(start):
            return [{'platform_id':str(n),'content':f'叮咚保险 内容{n}',
                     'source_url':f'https://m.weibo.cn/detail/{n}'} for n in range(start, start+10)]

        class Feed(LoadedPage):
            async def __aenter__(self): return self
            async def __aexit__(self,*_): pass
            async def html(self): return '<html>微博搜索结果</html>'
            async def _session_cmd(self,method,args):
                if method=='Page.navigate':
                    self.url=args['url'];self.payloads=rows(1);self.next_id=11
                    return {}
                return await super()._session_cmd(method,args)
            async def wheel_scroll(self,x,y,delta):
                self.wheels.append((x,y,delta))
                self.top=min(self.total-self.height,self.top+delta)
                if self.top+self.height>=self.total:
                    self.total+=3000;self.payloads.extend(rows(self.next_id));self.next_id+=10

        clock=[10000]
        async def sleep(seconds): clock[0]+=seconds
        with tempfile.TemporaryDirectory(prefix='offer-weibo-browse-') as temporary:
            store=MediaStore(Path(temporary)/'media.sqlite3')
            task=store.enqueue('weibo','叮咚保险',{'max_items':50,'max_scrolls':9,'strict_entity':False})
            task=store.claim();session=Feed()
            gate=ActionGate(store,task,lambda _message:True,now=lambda:clock[0],sleep=sleep)
            with patch('desktop.media_collector.asyncio.sleep',sleep),patch('desktop.media_collector.time',SimpleNamespace(monotonic=lambda:clock[0])):
                result=await collect(task,'native:weibo','electron://weibo',
                    lambda batch:store.ingest(task['id'],batch),lambda _message:True,
                    lambda *_args:session,action_guard=gate)
            saved=store.posts('weibo',task_id=task['id'],page_size=100)
            self.assertEqual(result['reason'],'target_reached')
            self.assertEqual(saved['total'],50)
            self.assertEqual({row['platform_id'] for row in saved['items']},{str(n) for n in range(1,51)})
            with store.connect() as db:
                actions=list(db.execute('SELECT kind,started_at FROM safety_actions ORDER BY id'))
            self.assertEqual([r['kind'] for r in actions],['search']+['scroll']*4)
            self.assertTrue(all(b['started_at']-a['started_at']>=120 for a,b in zip(actions,actions[1:])))


if __name__ == '__main__':
    unittest.main()
