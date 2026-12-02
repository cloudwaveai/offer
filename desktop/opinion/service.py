import json
import logging
from app.ai_client import AIError
from . import engine
from .backfill import Backfill
from .contracts import content_hash, validate_result
from .settings import OpinionSettings

log=logging.getLogger(__name__)


class OpinionService:
    def __init__(self,store,processor=None):
        self.store=store;self.repository=store.opinion
        self.settings=OpinionSettings(self.repository.root)
        self.backfill=Backfill(store)
        self.processor=processor or (lambda source,prompt:engine.assess(source,prompt,root=self.repository.root))

    def overview(self):
        try:ready=engine.model_ready();configuration_error=''
        except (OSError,ValueError):ready=False;configuration_error='AI模型配置无法读取'
        return self.settings.load() | self.repository.summary() | {'model_ready':ready,'configuration_error':configuration_error}

    @staticmethod
    def require_model():
        try:ready=engine.model_ready()
        except (OSError,ValueError) as error:raise ValueError('AI模型配置无法读取') from error
        if not ready:raise ValueError('请先在AI设置中选择已配置模型')

    def configure(self,enabled=None,concurrency=None):
        if enabled:self.require_model()
        self.settings.save(enabled,concurrency)
        return self.overview()

    def source(self,post_id,task_id=None):
        if task_id is not None:
            task=self.store.get_task(task_id)
            if task is None:raise KeyError('任务不存在')
            with self.store.connect() as db:
                if not db.execute('SELECT 1 FROM task_posts WHERE task_id=? AND post_id=?',(task_id,post_id)).fetchone():
                    raise KeyError('该任务中没有此记录')
            if task['platform']=='baidu' and self.store.baidu_results.has_snapshot(task_id):
                row=self.store.baidu_results.post(task_id,post_id)
                if row:return row
                raise KeyError('该任务中没有此正文快照')
        row=self.store.post(post_id)
        if row is None:raise KeyError('记录不存在')
        return row

    def analyse(self,post_id,task_id=None,force=True):
        self.require_model();row=self.source(post_id,task_id)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            queued=self.repository.enqueue(db,row,'manual',force)
            self.repository.enrich(db,[row])
        return {'queued':queued,'post_id':post_id,'ai_analysis':row['ai_analysis']}

    def fill(self,scope):
        self.require_model()
        return self.backfill.create(scope)

    def process_one(self):
        scanned=self.backfill.scan_one()
        job=self.repository.claim(self.settings.load()['auto_enabled'],'')
        if job is None:return scanned
        self.process_job(job)
        return True

    def process_job(self,job):
        try:
            prompt=engine.instruction(self.repository.root)
            if not self.repository.set_prompt(job,prompt):return 0
            source=json.loads(job['input_json'])
            result,metadata=self.processor(source,prompt)
            result=validate_result(result,source)
            self.repository.finish(job,result,metadata)
        except AIError as error:
            self.repository.finish(job,error=str(error))
            return 60 if error.status_code in (429,503,529) else 0
        except (OSError,ValueError):self.repository.finish(job,error='AI配置、输出格式或原文证据校验失败，请人工复核或重判')
        except Exception as error:
            log.error('Opinion assessment failed: %s',type(error).__name__)
            self.repository.finish(job,error='AI分析异常，未生成有效结论，请手动重判')
        return 0
