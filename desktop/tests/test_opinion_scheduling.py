import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Lock
from app.ai_client import AIError
from desktop.media_store import MediaStore
from desktop.opinion.runner import OpinionRunner
from desktop.opinion.settings import OpinionSettings
from desktop.tests.test_opinion import judgement


def wait_for(predicate):
    deadline=time.monotonic()+3
    while time.monotonic()<deadline:
        if predicate():return True
        Event().wait(.01)
    return False


class OpinionSchedulingTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='offer-opinion-schedule-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.store=MediaStore(self.root/'media.sqlite3')
        task=self.store.enqueue('weibo','保险',{'strict_entity':False});self.store.claim()
        self.store.ingest(task['id'],[{'platform_id':str(i),'content':f'保险理赔争议{i}。','source_url':f'https://example.org/{i}'} for i in range(3)])
        self.store.finish(task['id'],'done');self.rows=self.store.posts('weibo')['items']

    def enqueue(self,row,origin='manual'):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE');self.store.opinion.enqueue(db,row,origin)

    def test_capacity_spacing_and_lowering_concurrency_prevent_extra_dispatch(self):
        for row in self.rows:self.enqueue(row)
        release=Event();lock=Lock();started=[];active=[0];maximum=[0];now=[0.]
        def process(source,prompt):
            with lock:
                started.append(source['platform_id']);active[0]+=1;maximum[0]=max(maximum[0],active[0])
            release.wait(5)
            with lock:active[0]-=1
            return judgement(source),{'model':'fixture'}
        runner=OpinionRunner(self.store,process,clock=lambda:now[0])
        try:
            runner.tick();self.assertTrue(wait_for(lambda:len(started)==1))
            now[0]=1;runner.tick();self.assertEqual(len(started),1)
            now[0]=2;runner.tick();self.assertTrue(wait_for(lambda:len(started)==2))
            now[0]=4;runner.tick();self.assertEqual(len(started),2)
            OpinionSettings(self.root).save(concurrency=1)
            now[0]=6;runner.tick();self.assertEqual(len(started),2)
            release.set();self.assertTrue(wait_for(lambda:self.store.opinion.summary()['counts'].get('done')==2))
            now[0]=8;runner.tick();self.assertTrue(wait_for(lambda:self.store.opinion.summary()['counts'].get('done')==3))
            self.assertEqual(maximum[0],2);self.assertEqual(len(set(started)),3)
            runner.stop();now[0]=10;runner.tick();self.assertEqual(len(started),3)
        finally:release.set();runner.stop()

    def test_rate_limit_cools_the_shared_dispatcher_without_replaying_the_failed_job(self):
        for row in self.rows[:2]:self.enqueue(row)
        called=[];now=[100.]
        def process(source,prompt):
            called.append(source['platform_id'])
            if len(called)==1:raise AIError('AI 服务返回 HTTP 429',status_code=429)
            return judgement(source),{'model':'fixture'}
        runner=OpinionRunner(self.store,process,clock=lambda:now[0])
        try:
            runner.tick();self.assertTrue(wait_for(lambda:self.store.opinion.summary()['counts'].get('failed')==1))
            now[0]=102;runner.tick();self.assertEqual(len(called),1)
            now[0]=161;runner.tick();self.assertTrue(wait_for(lambda:self.store.opinion.summary()['counts'].get('done')==1))
            self.assertEqual(len(set(called)),2)
        finally:runner.stop()

    def test_old_bulk_work_is_not_starved_and_manual_work_precedes_new_automatic_work(self):
        self.enqueue(self.rows[0],'backfill');self.enqueue(self.rows[1],'auto');self.enqueue(self.rows[2],'manual')
        with self.store.connect() as db:
            db.execute('UPDATE opinion_jobs SET requested_at=? WHERE post_id=?',(time.time()-70,self.rows[0]['id']))
        jobs=[self.store.opinion.claim(True,'') for _ in range(3)]
        self.assertEqual([job['origin'] for job in jobs],['backfill','manual','auto'])

    def test_rejudge_waits_for_the_previous_request_for_the_same_version_to_finish(self):
        row=self.rows[0];self.enqueue(row);release=Event();entered=Event();calls=[];now=[0.]
        def process(source,prompt):
            calls.append(source['platform_id']);entered.set();release.wait(5)
            return judgement(source),{'model':'fixture'}
        runner=OpinionRunner(self.store,process,clock=lambda:now[0])
        try:
            runner.tick();self.assertTrue(entered.wait(2))
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE');self.store.opinion.enqueue(db,row,'manual',force=True)
            now[0]=2;runner.tick();self.assertEqual(len(calls),1)
            release.set();self.assertTrue(wait_for(lambda:not any(worker.is_alive() for worker,_ in runner.active)))
            self.assertEqual(self.store.post(row['id'])['ai_analysis']['status'],'pending')
            now[0]=4;runner.tick();self.assertTrue(wait_for(lambda:self.store.post(row['id'])['ai_analysis']['status']=='done'))
            self.assertEqual(len(calls),2)
        finally:release.set();runner.stop()
