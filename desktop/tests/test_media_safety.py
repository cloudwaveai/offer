"""Offline safety state-machine checks; never open websites or user databases."""
import asyncio
import concurrent.futures
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'collector'),str(ROOT/'backend')]
from desktop.media_store import MediaStore
from desktop.media_safety import ActionGate, SafetyPolicy, SafetyPause
from desktop.media_collector import MediaPaused, MediaTransport
from desktop.media_worker import execute


class BudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'media.sqlite3';self.store=MediaStore(self.path)
        self.task=self.store.enqueue('weibo','半糖',{});self.task=self.store.claim()
        self.policy=SafetyPolicy(hourly_actions=2,daily_actions=3)

    def test_concurrent_reservations_cannot_send_two_actions(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            decisions=list(pool.map(lambda _:self.store.reserve_action(self.task['id'],'scroll',self.policy,10000),range(2)))
        self.assertEqual(sorted(x['state'] for x in decisions),['allowed','wait'])
        with self.store.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM safety_actions').fetchone()[0],1)

    def test_restart_manual_unblock_and_new_task_do_not_reset_budget(self):
        self.store.reserve_action(self.task['id'],'search',self.policy,10000)
        self.store.reserve_action(self.task['id'],'scroll',self.policy,10121)
        self.store.set_blocked('weibo',True);self.store.set_blocked('weibo',False)
        reopened=MediaStore(self.path)
        decision=reopened.reserve_action(self.task['id'],'next_page',self.policy,10242)
        self.assertEqual(decision['reason'],'hourly_budget')
        self.assertEqual(reopened.reserve_action(self.task['id'],'next_page',self.policy,14000)['state'],'allowed')
        self.assertEqual(reopened.reserve_action(self.task['id'],'scroll',self.policy,14121)['reason'],'daily_budget')

    def test_task_cooldown_survives_restart_without_blocking_other_sites(self):
        self.store.finish(self.task['id'],'done')
        self.store.finish_safety_task('weibo')
        self.store.enqueue('weibo','环平',{})
        self.store.enqueue('toutiao','保险',{})
        reopened=MediaStore(self.path)
        self.assertEqual(reopened.claim()['platform'],'toutiao')
        self.assertIsNone(reopened.claim())

    def test_escalating_cooldown_does_not_disappear_on_unblock(self):
        self.store.finish_safety_task('weibo',True,now=10000)
        self.store.finish_safety_task('weibo',True,now=10001)
        self.store.set_blocked('weibo',False)
        decision=MediaStore(self.path).reserve_action(self.task['id'],'scroll',self.policy,10002)
        self.assertEqual(decision['state'],'wait')
        self.assertEqual(decision['until'],17201)

    def test_worker_exit_keeps_uncertain_attempt_and_pauses_site(self):
        self.store.reserve_action(self.task['id'],'search',self.policy,10000)
        self.store.recover()
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT outcome FROM safety_actions').fetchone()[0],'uncertain')
            self.assertTrue(db.execute('SELECT blocked FROM platform_state WHERE platform="weibo"').fetchone()[0])
            self.assertGreater(db.execute('SELECT next_task_at FROM safety_state').fetchone()[0],0)

    def test_cancelled_task_never_gets_an_action_reservation(self):
        self.store.pause(self.task['id'])
        self.assertEqual(self.store.reserve_action(self.task['id'],'scroll',self.policy,10000)['state'],'stop')

    def test_server_wait_survives_restart_local_failure_and_unblock(self):
        deadline=time.time()+7200
        self.store.defer_until('weibo',deadline)
        self.store.defer_until('weibo',time.time()+60)
        self.store.finish_safety_task('weibo',anomaly=True)
        self.store.set_blocked('weibo',False)
        reopened=MediaStore(self.path)
        self.assertGreaterEqual(next(x for x in reopened.sources() if x['platform']=='weibo')['safety']['next_task_at'],deadline)


class GateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=MediaStore(Path(self.tmp.name)/'media.sqlite3')
        self.task=self.store.enqueue('weibo','半糖',{});self.task=self.store.claim()
        self.clock=10000;self.calls=[]
        async def sleep(seconds):self.clock+=seconds
        self.gate=ActionGate(self.store,self.task,lambda message:True,now=lambda:self.clock,sleep=sleep)

    async def test_waiting_is_local_and_minimum_interval_is_enforced(self):
        async def op():self.calls.append(self.clock)
        await self.gate.perform('search',op)
        await self.gate.perform('scroll',op)
        self.assertEqual(self.calls,[10000,10120])

    async def test_unknown_acknowledgement_is_audited_without_replay(self):
        async def op():
            self.calls.append(1);raise TimeoutError()
        with self.assertRaises(TimeoutError):await self.gate.perform('next_page',op)
        self.assertEqual(len(self.calls),1)
        with self.store.connect() as db:
            row=db.execute('SELECT outcome,detail FROM safety_actions').fetchone()
            self.assertEqual(tuple(row),('uncertain','TimeoutError'))

    async def test_unconfirmed_search_keeps_action_budget_without_a_platform_cooldown(self):
        task = self.store.enqueue('douyin', '环平', {})
        self.store.claim()
        from desktop.media_safety import POLICY
        now = time.time()
        reservation = self.store.reserve_action(task['id'], 'search', POLICY, now)
        self.store.finish_action(reservation['action_id'], 'uncertain')
        async def unconfirmed(*args):
            raise SafetyPause('search_page_unconfirmed', '未确认抖音已进入对应搜索页')
        await execute(self.store, task, {}, {'douyin': 'native:douyin'}, unconfirmed)
        source = next(item for item in self.store.sources() if item['platform'] == 'douyin')
        self.assertEqual(self.store.get_task(task['id'])['status'], 'paused')
        self.assertFalse(source['blocked'])
        self.assertEqual(source['safety']['next_task_at'], 0)
        next_task = self.store.enqueue('douyin', '环平保险', {})
        self.store.claim()
        decision = self.store.reserve_action(next_task['id'], 'search', POLICY, now + 1)
        self.assertEqual(decision['until'], now + POLICY.action_interval)

    async def test_user_can_pause_local_wait_without_sending_more_input(self):
        async def op():self.calls.append(1)
        await self.gate.perform('search',op)
        self.gate.checkpoint=lambda message:self.clock<10002
        with self.assertRaises(MediaPaused):await self.gate.perform('scroll',op)
        self.assertEqual(self.calls,[1])

    async def test_budget_exhaustion_does_not_call_operation(self):
        async def op():self.calls.append(1)
        self.gate.policy=SafetyPolicy(hourly_actions=1)
        await self.gate.perform('search',op)
        with self.assertRaises(SafetyPause):await self.gate.perform('scroll',op)
        self.assertEqual(self.calls,[1])

    async def test_verification_interrupts_local_wait_before_more_input(self):
        from desktop.media_collector import MediaRisk
        async def op():self.calls.append(1)
        await self.gate.perform('search',op)
        async def attention():
            if self.clock>=10002:raise MediaRisk('验证')
        self.gate.attention_check=attention
        with self.assertRaises(MediaRisk):await self.gate.perform('scroll',op)
        self.assertEqual(self.calls,[1])
        self.assertLess(self.clock,10120)

    async def test_manual_unblock_requires_host_check_and_keeps_budget(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from unittest.mock import Mock
        from desktop.media_api import create_router
        self.store.reserve_action(self.task['id'],'search',self.gate.policy,self.clock)
        self.store.set_blocked('weibo',True)
        dispatch=Mock(return_value=None);app=FastAPI()
        app.include_router(create_router(lambda:True,lambda:self.store,dispatch))
        with TestClient(app) as client:
            url='/api/desktop/media/sources/weibo/unblock'
            self.assertEqual(client.post(url).status_code,409)
            self.assertTrue(next(x for x in self.store.sources() if x['platform']=='weibo')['blocked'])
            dispatch.return_value={'state':'clear'}
            self.assertEqual(client.post(url).status_code,200)
            dispatch.assert_called_with('media-clear',{'role':'weibo'})
        self.assertEqual(self.store.reserve_action(self.task['id'],'scroll',self.gate.policy,self.clock)['state'],'wait')

    async def test_control_error_is_not_reported_as_website_verification(self):
        async def fake(task,target,endpoint,on_batch,checkpoint):raise MediaTransport('控制超时')
        await execute(self.store,self.task,{}, {'weibo':'native:weibo'},fake)
        result=self.store.get_task(self.task['id'])
        self.assertEqual((result['status'],result['reason']),('failed','page_or_control_error'))
        self.assertTrue(next(x for x in self.store.sources() if x['platform']=='weibo')['blocked'])

    async def test_worker_preserves_host_wait_without_another_website_operation(self):
        from unittest.mock import patch
        from desktop.media_collector import MediaRisk
        deadline=time.time()+7200
        async def fake(*args):raise MediaRisk('平台要求等待')
        with patch.dict('os.environ',{'OFFER_CONTROL_PORT':'1'}),patch('desktop.control.dispatch_action',return_value={'blocked':True,'retry_after_at':deadline}) as status:
            await execute(self.store,self.task,{}, {'weibo':'native:weibo'},fake)
        status.assert_called_once_with('media-status',{'role':'weibo'})
        self.assertEqual(self.store.get_task(self.task['id'])['status'],'risk')
        self.assertGreaterEqual(next(x for x in self.store.sources() if x['platform']=='weibo')['safety']['next_task_at'],deadline)

    async def test_manual_clear_reports_site_wait_without_clearing_local_pause(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from unittest.mock import Mock
        from desktop.media_api import create_router
        from desktop.control import MediaCooldownError
        self.store.set_blocked('weibo',True)
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        app.include_router(create_router(lambda:True,lambda:self.store,Mock(side_effect=MediaCooldownError(time.time()+7200))))
        with TestClient(app) as client:
            response=client.post('/api/desktop/media/sources/weibo/unblock')
            self.assertEqual(response.status_code,409)
            self.assertIn('站点要求继续等待至',response.json()['detail'])
        self.assertTrue(next(x for x in self.store.sources() if x['platform']=='weibo')['blocked'])


if __name__=='__main__':unittest.main()
