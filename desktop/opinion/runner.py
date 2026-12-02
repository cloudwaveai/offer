"""Bounded AI dispatch independent of website collection and foreground windows."""
import logging
import time
from threading import Event, Lock, Thread
from .service import OpinionService

log=logging.getLogger(__name__)

class OpinionRunner:
    def __init__(self,store,processor=None,*,clock=time.monotonic):
        self.service=OpinionService(store,processor)
        self.stop_event=Event();self.thread=None;self.active=[]
        self.lock=Lock();self.clock=clock;self.next_start=0

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():return
            if any(worker.is_alive() for worker,_ in self.active):
                raise RuntimeError('在途AI请求尚未结束，不能恢复领取')
            self.service.repository.recover();self.stop_event.clear()
            self.thread=Thread(target=self.run,name='opinion-dispatch',daemon=True);self.thread.start()

    def tick(self):
        config=self.service.settings.load()
        with self.lock:
            self.active=[item for item in self.active if item[0].is_alive()]
            if self.stop_event.is_set() or len(self.active)>=config['concurrency'] or self.clock()<self.next_start:return
            if self.service.repository.pending_backfill()<100:self.service.backfill.scan_one()
            job=self.service.repository.claim(config['auto_enabled'],'',[key for _,key in self.active])
            if job is None:return
            self.next_start=self.clock()+2
            worker=Thread(target=self.work,args=(job,),name='opinion-job',daemon=True)
            self.active.append((worker,(job['post_id'],job['input_hash'])));worker.start()

    def work(self,job):
        try:
            cooldown=self.service.process_job(job)
            if cooldown:
                with self.lock:self.next_start=max(self.next_start,self.clock()+cooldown)
        except Exception as error:
            log.error('Opinion result persistence failed: %s',type(error).__name__)

    def run(self):
        while not self.stop_event.is_set():
            try:self.tick()
            except Exception as error:log.error('Opinion queue unavailable: %s',type(error).__name__)
            self.stop_event.wait(.2 if self.active else 2)

    def stop(self):
        with self.lock:
            self.stop_event.set();workers=[self.thread,*[worker for worker,_ in self.active]]
        deadline=time.monotonic()+2
        for worker in workers:
            if worker:worker.join(timeout=max(0,deadline-time.monotonic()))
