"""One isolated worker serializes media searches and preserves partial results."""
import asyncio
import logging
import os
import time

from . import state
from .media_store import MediaStore
from .media_collector import collect, MediaPaused, MediaInputNotSent, MediaRisk, MediaTransport
from .media_native_baidu import collect_baidu
from .platforms import PLATFORMS
from .media_safety import ActionGate, SafetyPause
from crawler.electron_transport import ElectronSafetyError, ElectronHostError

log=logging.getLogger(__name__)


async def preserve_site_wait(store,platform):
    if not os.environ.get('OFFER_CONTROL_PORT'):return
    from .control import dispatch_action
    try:
        status=await asyncio.to_thread(dispatch_action,'media-status',{'role':platform})
        if isinstance(status,dict):store.defer_until(platform,status.get('retry_after_at',0))
    except Exception:
        # The persistent host latch still refuses early clearing if IPC is down.
        log.warning('Unable to read local site wait; platform remains paused')


async def execute(store,task,runtime,targets,collector=collect,native_collector=collect_baidu):
    last_heartbeat=0
    def checkpoint(message=''):
        nonlocal last_heartbeat
        if time.monotonic()-last_heartbeat>=20:
            store.heartbeat();last_heartbeat=time.monotonic()
        return store.checkpoint(task['id'],message)
    try:
        gate=ActionGate(store,task,checkpoint)
        batch=lambda records:store.ingest(task['id'],records)
        if task['platform']=='baidu':
            if targets.get(task['platform'])!='native:'+task['platform']: raise RuntimeError('百度内置页面尚未就绪')
            result=await native_collector(task,batch,checkpoint,**({'action_guard':gate,
                'on_page':lambda snapshot,records:store.related.ingest_page(task['id'],snapshot,records)}
                if native_collector is collect_baidu else {}))
        else:
            target=targets.get(task['platform'])
            if target!='native:'+task['platform']: raise RuntimeError('平台内置页面尚未就绪')
            result=await collector(task,target,'electron://'+task['platform'],batch,checkpoint,
                                   **({'action_guard':gate} if collector is collect else {}))
        store.finish(task['id'],'done',result['reason'],'本轮采集结束',result.get('watermark',''))
    except MediaInputNotSent as error:
        store.finish(task['id'],'paused','input_not_sent',str(error))
    except MediaPaused as error:
        store.finish(task['id'],'paused','user_pause',str(error))
    except SafetyPause as error:
        store.finish(task['id'],'paused',error.reason,str(error))
    except (MediaRisk,ElectronSafetyError) as error:
        store.set_blocked(task['platform'],True,str(error))
        await preserve_site_wait(store,task['platform'])
        store.finish(task['id'],'risk','platform_attention_required',str(error))
    except (MediaTransport,ElectronHostError) as error:
        store.set_blocked(task['platform'],True,str(error))
        store.finish(task['id'],'failed','page_or_control_error',str(error))
    except Exception as error:
        log.exception('Media task %s stopped',task['id'])
        store.set_blocked(task['platform'],True,'任务异常停止，请检查平台页后解除暂停')
        store.finish(task['id'],'failed',type(error).__name__,str(error)[:500])
    finally:
        finished=store.get_task(task['id'])
        if finished['reason'] not in ('input_not_sent', 'search_page_unconfirmed'):
            store.finish_safety_task(task['platform'],anomaly=finished['status'] in ('risk','failed'),successful=finished['status']=='done')


def run():
    store=MediaStore();store.recover();last_heartbeat=0
    while True:
        if time.monotonic()-last_heartbeat>=20:
            store.heartbeat();last_heartbeat=time.monotonic()
        store.schedule_due()
        task=store.claim()
        if task:
            runtime=state.read_json(state.data_root()/'runtime.json')
            targets=state.read_json(state.data_root()/'browser_targets.json')
            asyncio.run(execute(store,task,runtime,targets))
        time.sleep(5)
