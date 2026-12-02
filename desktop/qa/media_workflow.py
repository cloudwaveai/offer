"""Production workers/parsers/store/API, against isolated locally served pages."""
import asyncio
import csv
import io
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'collector'),str(ROOT/'backend')]
from fastapi import FastAPI
from fastapi.testclient import TestClient
from desktop.media_store import MediaStore
from desktop.media_api import create_router
from desktop.media_safety import ActionGate,SafetyPolicy
from desktop.media_worker import execute
from desktop.control import dispatch_action

directory=Path(os.environ['OFFER_QA_DIRECTORY']);store=MediaStore(directory/'qa-media.sqlite3')
fast=SafetyPolicy(action_interval=.4,hourly_actions=100,daily_actions=200,task_cooldown=0,anomaly_cooldown=1)
app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None);app.include_router(create_router(lambda:True,lambda:store,dispatch=dispatch_action))
results=[]
production_pacing=os.environ.get('OFFER_QA_PRODUCTION_PACING')=='1'
baidu_only=os.environ.get('OFFER_QA_BAIDU_ONLY')=='1'

def report():
    data={'ok':True,'production_pacing':production_pacing,'results':results}
    (directory/'workflow-result.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(data,ensure_ascii=False),flush=True)

async def main():
    with TestClient(app) as client:
        for platform in (('baidu',) if baidu_only else ('toutiao','weibo','douyin','baidu')):
            body={'platform':platform,'keyword':'本地测试','options':{'sort':0,'strict_entity':False,'max_items':8,'max_scrolls':4}}
            created=client.post('/api/desktop/media/tasks',json=body);assert created.status_code==200,created.text
            task=store.claim();assert task['platform']==platform
            await execute(store,task,{}, {platform:'native:'+platform})
            done=store.get_task(task['id']);assert done['status']=='done',done
            posts=client.get('/api/desktop/media/posts',params={'platform':platform,'task_id':task['id'],'include_duplicates':True}).json()
            assert posts['total']==8,posts
            exported=client.get('/api/desktop/media/export',params={'platform':platform,'task_id':task['id'],'include_duplicates':True})
            rows=list(csv.reader(io.StringIO(exported.text.lstrip('\ufeff'))));assert len(rows)==9,len(rows)
            steps={str(row['data'].get('search_step',row['data'].get('search_offset'))) for row in store.posts(platform,task_id=task['id'],include_duplicates=True)['items']}
            assert len(steps)>=2,steps
            results.append({'platform':platform,'task':task['id'],'status':done['status'],'records':posts['total'],'steps':sorted(steps),'export_rows':len(rows)-1})
            print(json.dumps({'platform':platform,'status':done['status'],'records':posts['total']},ensure_ascii=False),flush=True)
        if production_pacing or baidu_only:
            report();return
        # Pause through the real API immediately after the first committed batch.
        created=client.post('/api/desktop/media/tasks',json={
            'platform':'douyin','keyword':'本地暂停','options':{'sort':0,'strict_entity':False,'max_items':20,'max_scrolls':4}})
        assert created.status_code==200,created.text
        task=store.claim();ingest=store.ingest
        def pause_after_save(task_id,records):
            added=ingest(task_id,records)
            paused=client.post(f'/api/desktop/media/tasks/{task_id}/pause')
            assert paused.status_code==200,paused.text
            return added
        with patch.object(store,'ingest',side_effect=pause_after_save):
            await execute(store,task,{}, {'douyin':'native:douyin'})
        done=store.get_task(task['id'])
        assert done['status']=='paused' and done['reason']=='user_pause',done
        posts=store.posts('douyin',task_id=task['id'],include_duplicates=True)
        assert posts['total']==5,posts
        with store.connect() as db:
            actions=[dict(row) for row in db.execute('SELECT kind,outcome FROM safety_actions WHERE task_id=?',(task['id'],))]
        assert len(actions)==1 and actions[0]['kind']=='search',actions
        exported=client.get('/api/desktop/media/export',params={'platform':'douyin','task_id':task['id'],'include_duplicates':True})
        rows=list(csv.reader(io.StringIO(exported.text.lstrip('\ufeff'))));assert len(rows)==6,len(rows)
        results.append({'scenario':'pause_after_save','status':done['status'],'records':posts['total'],'actions':actions,'export_rows':len(rows)-1})

        options={'sort':2,'publish_time':7,'duration':'0-1','scope':'follow','content_type':'note',
                 'strict_entity':False,'max_items':8,'max_scrolls':2}
        created=client.post('/api/desktop/media/tasks',json={'platform':'douyin','keyword':'本地筛选','options':options})
        assert created.status_code==200,created.text
        task=store.claim();await execute(store,task,{}, {'douyin':'native:douyin'})
        done=store.get_task(task['id']);assert done['status']=='done',done
        posts=store.posts('douyin',task_id=task['id'],include_duplicates=True)
        assert posts['total']==8 and all('/note/' in row['source_url'] for row in posts['items']),posts
        with store.connect() as db:
            actions=[dict(row) for row in db.execute('SELECT kind,outcome FROM safety_actions WHERE task_id=?',(task['id'],))]
        assert sum(a['kind']=='filter' for a in actions)==5 and all(a['outcome']=='acknowledged' for a in actions),actions
        results.append({'scenario':'douyin_all_filter_groups','status':done['status'],'records':posts['total'],
                        'filter_groups':['sort','publish_time','duration','scope','content_type'],'actions':actions})

        created=client.post('/api/desktop/media/tasks',json={'platform':'weibo','keyword':'本地末尾',
            'options':{'strict_entity':False,'max_items':10,'max_scrolls':2}})
        assert created.status_code==200,created.text
        task=store.claim();await execute(store,task,{}, {'weibo':'native:weibo'})
        done=store.get_task(task['id']);assert done['status']=='done' and done['reason']=='no_more_results',done
        assert store.posts('weibo',task_id=task['id'],include_duplicates=True)['total']==1
        assert not next(item for item in store.sources() if item['platform']=='weibo')['blocked']
        results.append({'scenario':'short_result_list','status':done['status'],'reason':done['reason'],'records':1})

        for keyword,count,reason in (('本地结束',1,'no_more_results'),('本地结束空',0,'empty_search')):
            created=client.post('/api/desktop/media/tasks',json={'platform':'douyin','keyword':keyword,
                'options':{'sort':0,'strict_entity':False,'max_items':10,'max_scrolls':2}})
            assert created.status_code==200,created.text
            task=store.claim();await execute(store,task,{}, {'douyin':'native:douyin'})
            done=store.get_task(task['id']);assert done['status']=='done' and done['reason']==reason,done
            assert store.posts('douyin',task_id=task['id'],include_duplicates=True)['total']==count
            with store.connect() as db:
                actions=[dict(row) for row in db.execute('SELECT kind,outcome FROM safety_actions WHERE task_id=?',(task['id'],))]
            assert [row['kind'] for row in actions]==['search'],actions
            results.append({'scenario':'douyin_visible_end_marker','keyword':keyword,'records':count,'reason':reason,'actions':actions})

        # The local page displays a fixture challenge after the first native wheel.
        created=client.post('/api/desktop/media/tasks',json={
            'platform':'toutiao','keyword':'本地验证','options':{'sort':0,'strict_entity':False,'max_items':20,'max_scrolls':4}})
        assert created.status_code==200,created.text
        task=store.claim();await execute(store,task,{}, {'toutiao':'native:toutiao'})
        done=store.get_task(task['id'])
        assert done['status']=='risk' and done['reason']=='platform_attention_required',done
        posts=store.posts('toutiao',task_id=task['id'],include_duplicates=True)
        assert posts['total']==5,posts
        with store.connect() as db:
            actions=[dict(row) for row in db.execute('SELECT kind,outcome FROM safety_actions WHERE task_id=?',(task['id'],))]
        assert [row['kind'] for row in actions]==['search','scroll'],actions
        restored=MediaStore(directory/'qa-media.sqlite3')
        assert next(source for source in restored.sources() if source['platform']=='toutiao')['blocked']
        refused=client.post('/api/desktop/media/tasks',json={'platform':'toutiao','keyword':'禁止重放'})
        assert refused.status_code==409,refused.text
        exported=client.get('/api/desktop/media/export',params={'platform':'toutiao','task_id':task['id'],'include_duplicates':True})
        rows=list(csv.reader(io.StringIO(exported.text.lstrip('\ufeff'))));assert len(rows)==6,len(rows)
        results.append({'scenario':'verification_after_scroll','status':done['status'],'records':posts['total'],'actions':actions,
                        'persistent_block':True,'new_task_refused':refused.status_code,'export_rows':len(rows)-1})
    report()

if production_pacing:
    asyncio.run(main())
else:
    with patch('desktop.media_safety.POLICY',fast),patch('desktop.media_worker.ActionGate',side_effect=lambda *args:ActionGate(*args,policy=fast)),patch('desktop.media_collector.MIN_ACTION_INTERVAL',.4),patch('desktop.media_collector.random.uniform',side_effect=lambda low,high:(low+min(high,low+.2))/2),patch('desktop.media_native_baidu.MIN_ACTION_INTERVAL',60):
        asyncio.run(main())
