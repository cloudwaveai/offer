"""Authenticated desktop-only API for the integrated media workspace."""
import csv
import asyncio
import io
import sqlite3
from pymysql.err import IntegrityError as MySQLIntegrityError
from datetime import datetime
from functools import lru_cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from .media_store import MediaStore
from .platforms import MEDIA_PLATFORMS
from .control import MediaCooldownError
from .douyin_search_only import search_douyin_page
from .toutiao_search_only import search_toutiao_page
from .media_collector import MediaRisk, MediaTransport
from .media_safety import SafetyPause
from crawler.electron_transport import ElectronHostError, ElectronSafetyError

Platform=Literal['douyin','weibo','toutiao','baidu']


class Options(BaseModel):
    model_config=ConfigDict(extra='forbid')
    max_items:int=Field(default=40,ge=1,le=200)
    max_scrolls:int=Field(default=2,ge=0,le=9)
    max_pages:int|None=Field(default=None,ge=1,le=10,strict=True,exclude=True)
    strict_entity:bool=False
    aliases:list[str]=Field(default_factory=list,max_length=20)
    sort:Literal[0,1,2]=0
    publish_time:Literal[0,1,7,180]=0
    duration:Literal['','0-1','1-5','5-10000']=''
    scope:Literal['','follow','watched','unwatched']=''
    content_type:Literal['','video','note']=''

    @field_validator('aliases')
    @classmethod
    def clean_aliases(cls,value):
        result=list(dict.fromkeys(alias.strip() for alias in value if alias.strip()))
        if any(len(alias)>100 for alias in result): raise ValueError('别名过长')
        return result


class TaskInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    platform:Platform
    keyword:str=Field(min_length=1,max_length=100)
    options:Options=Field(default_factory=Options)
    plan_id:int|None=Field(default=None,ge=1)

    def collection_options(self):
        from .media_options import collection_options
        values=self.options.model_dump(exclude_unset=self.platform=='baidu',exclude_none=True)
        if self.options.max_pages is not None:values['max_pages']=self.options.max_pages
        return collection_options(self.platform,values)

    @model_validator(mode='after')
    def validate_pages_platform(self):
        if self.platform!='baidu' and self.options.max_pages is not None:raise ValueError('采集页数仅用于百度')
        return self

    @field_validator('keyword')
    @classmethod
    def clean_keyword(cls,value):
        value=value.strip()
        if not value: raise ValueError('关键词不能为空')
        return value


class PlanInput(TaskInput):
    enabled:bool=False
    interval_minutes:int=Field(default=1440,ge=30,le=10080)


class SearchOnlyInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    keyword: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


def create_router(current_user,store_factory=MediaStore,dispatch=None,status_provider=None):
    router=APIRouter(prefix='/api/desktop/media',dependencies=[Depends(current_user)])

    # The store owns only a path; connections remain scoped to each operation/thread.
    @lru_cache(maxsize=1)
    def store(): return store_factory()
    def call(function,*args,**kwargs):
        try: return function(*args,**kwargs)
        except KeyError as error: raise HTTPException(404,str(error)) from error
        except ValueError as error: raise HTTPException(409,str(error)) from error
        except (sqlite3.IntegrityError,MySQLIntegrityError) as error: raise HTTPException(409,'数据唯一性或关联约束冲突，请检查任务和计划') from error
    def required_task(db,task_id):
        task=db.get_task(task_id)
        if task is None: raise HTTPException(404,'任务不存在')
        return task

    @router.get('/sources')
    def sources(db=Depends(store)):
        items = db.sources()
        if status_provider:
            states = {item['platform']: item for item in status_provider()['items']}
            for item in items:
                item.pop('worker_online', None)
                item['login'] = states[item['platform']]['login']
                item['available'] = states[item['platform']]['available']
                item['blocked'] = bool(item['blocked'] or states[item['platform']]['blocked'])
        return {'items': items}

    @router.post('/sources/{platform}/search')
    def search_only(platform: Literal['douyin','toutiao'], body: SearchOnlyInput, db=Depends(store)):
        decision = db.reserve_manual_search(platform)
        if decision['state'] == 'wait':
            until = datetime.fromtimestamp(decision['until']).strftime('%H:%M:%S')
            raise HTTPException(429, f'下一次可搜索时间为 {until}')
        if decision['state'] != 'allowed':
            raise HTTPException(409, decision['message'])
        outcome, detail = 'uncertain', ''
        try:
            search = search_toutiao_page if platform == 'toutiao' else search_douyin_page
            url = asyncio.run(asyncio.wait_for(search(body.keyword), timeout=65))
            outcome = 'acknowledged'
            return {'keyword': body.keyword, 'url': url}
        except (MediaRisk, ElectronSafetyError) as error:
            detail = type(error).__name__
            db.set_blocked(platform, True, str(error))
            raise HTTPException(409, str(error)) from error
        except (MediaTransport, ElectronHostError, SafetyPause, TimeoutError) as error:
            detail = type(error).__name__
            raise HTTPException(409, str(error) or '搜索页面确认超时') from error
        finally:
            db.finish_action(decision['action_id'], outcome, detail)

    @router.post('/sources/{platform}/open')
    def open_source(platform:Platform):
        if dispatch is None: raise HTTPException(503,'桌面宿主未就绪')
        try: dispatch('login-'+platform)
        except Exception as error: raise HTTPException(503,'平台页尚未就绪') from error
        return {'success':True}

    @router.post('/sources/{platform}/unblock')
    def unblock(platform:Platform,db=Depends(store)):
        if dispatch is None: raise HTTPException(503,'桌面安全检查未就绪')
        try: checked=dispatch('media-clear',{'role':platform})
        except MediaCooldownError as error:
            try: waiting='至 '+datetime.fromtimestamp(error.deadline).astimezone().isoformat(timespec='seconds')
            except (ValueError,OverflowError,OSError):waiting='，等待时间超出本机可显示范围'
            raise HTTPException(409,'站点要求继续等待'+waiting+'；保持暂停，不会自动重试') from error
        except Exception as error: raise HTTPException(409,'平台页仍有验证或无法确认，请先人工处理，自动采集保持暂停') from error
        if not isinstance(checked,dict) or checked.get('state')!='clear':
            raise HTTPException(409,'无法确认平台页已恢复，自动采集保持暂停')
        db.set_blocked(platform,False);return {'success':True}

    @router.get('/plans')
    def plans(platform:Platform,db=Depends(store)): return {'items':db.plans(platform)}

    @router.post('/plans')
    def create_plan(body:PlanInput,db=Depends(store)):
        data=body.model_dump();data.pop('plan_id',None)
        data['options']=body.collection_options()
        return call(db.save_plan,data)

    @router.put('/plans/{plan_id}')
    def update_plan(plan_id:int,body:PlanInput,db=Depends(store)):
        data=body.model_dump();data.pop('plan_id',None)
        data['options']=body.collection_options()
        return call(db.save_plan,data,plan_id)

    @router.delete('/plans/{plan_id}')
    def delete_plan(plan_id:int,db=Depends(store)):
        call(db.delete_plan,plan_id);return {'success':True}

    @router.post('/tasks')
    def create_task(body:TaskInput,db=Depends(store)):
        return call(db.enqueue,body.platform,body.keyword,body.collection_options(),body.plan_id)

    @router.get('/tasks')
    def tasks(platform:Platform,page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),db=Depends(store)):
        return db.tasks(platform,page,page_size,summary=True)

    @router.get('/tasks/{task_id}')
    def task(task_id:int,db=Depends(store)):
        result=required_task(db,task_id)
        return {**result,'archive':db.baidu_results.info(task_id)} if result['platform']=='baidu' else result

    @router.post('/tasks/{task_id}/pause')
    def pause_task(task_id:int,db=Depends(store)):
        call(db.pause,task_id);return required_task(db,task_id)

    @router.post('/tasks/{task_id}/rerun')
    def rerun_task(task_id:int,db=Depends(store)):
        task=required_task(db,task_id)
        if task['status'] in ('running','pending'): raise HTTPException(409,'任务仍在执行或排队')
        # A historical task remains rerunnable after its plan is edited or deleted.
        # Manual reruns use its filter snapshot without advancing a plan's watermark.
        options={key:value for key,value in task['options'].items() if key!='since'}
        return call(db.enqueue,task['platform'],task['keyword'],options)

    @router.get('/keywords')
    def keywords(platform:Platform,q:str=Query('',max_length=100),page:int=Query(1,ge=1),
                 page_size:int=Query(50,ge=1,le=100),db=Depends(store)):
        return db.keywords(platform,q,page,page_size)

    @router.get('/posts')
    def posts(platform:Platform,page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),
              task_id:int|None=Query(None,ge=1),q:str=Query('',max_length=100),
              include_duplicates:bool=False,keyword:str=Query('',max_length=100),
              recognition:Literal['all','recognized','unrecognized']='all',
              db=Depends(store)):
        return db.posts(platform,page,page_size,task_id,q,include_duplicates,summary=True,keyword=keyword,recognition=recognition)

    def read_post(db,post_id,task_id=None):
        if task_id is not None:
            required_task(db,task_id)
            with db.connect() as connection:
                if not connection.execute('SELECT 1 FROM task_posts WHERE task_id=? AND post_id=?',(task_id,post_id)).fetchone():
                    raise HTTPException(404,'该任务中没有此记录')
        if task_id is not None and db.baidu_results.has_snapshot(task_id):
            result=db.baidu_results.post(task_id,post_id)
        else:result=db.post(post_id)
        if result is None: raise HTTPException(404,'记录不存在')
        return result

    @router.get('/posts/{post_id}')
    def post(post_id:int,task_id:int|None=Query(None,ge=1),db=Depends(store)):
        return read_post(db,post_id,task_id)

    @router.get('/posts/{post_id}/occurrences')
    def occurrences(post_id:int,page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),db=Depends(store)):
        return call(db.baidu.occurrences,post_id,page,page_size)

    @router.get('/posts/{post_id}/assets/{asset_id}')
    def image(post_id:int,asset_id:str,task_id:int|None=Query(None,ge=1),db=Depends(store)):
        from .media_assets import asset_response
        result=read_post(db,post_id,task_id)
        return asset_response(result,asset_id)

    @router.post('/posts/{post_id}/open')
    def open_post(post_id:int,db=Depends(store)):
        result=db.post(post_id)
        if result is None: raise HTTPException(404,'记录不存在')
        with db.connect() as connection:
            busy=connection.execute("SELECT 1 FROM tasks WHERE platform=? AND status='running'",(result['platform'],)).fetchone()
        if busy: raise HTTPException(409,'该平台正在采集，请先暂停任务再打开原文')
        from urllib.parse import urlsplit
        url=urlsplit(result['source_url'])
        if url.scheme!='https' or not url.hostname or url.username or url.password:
            raise HTTPException(409,'该原文链接不支持在软件内打开')
        if dispatch is None: raise HTTPException(503,'桌面宿主未就绪')
        try: dispatch('browse-'+result['platform'],{'url':result['source_url']})
        except Exception as error: raise HTTPException(503,'原文页面打开失败') from error
        return {'success':True}

    @router.get('/export')
    def export(platform:Platform,task_id:int|None=Query(None,ge=1),include_duplicates:bool=False,
               q:str=Query('',max_length=100),keyword:str=Query('',max_length=100),db=Depends(store)):
        def generate():
            yield '\ufeff'
            buffer=io.StringIO();writer=csv.writer(buffer)
            writer.writerow(['平台','标题','内容','作者','发布时间','原始链接'])
            yield buffer.getvalue();buffer.seek(0);buffer.truncate(0)
            with db.connect() as connection:
                connection.execute('BEGIN')
                source,where,args=db.post_query(platform,task_id,q,include_duplicates,keyword)
                columns='p.title,p.content,p.author,p.published_at,p.source_url'
                read=getattr(connection,'stream',connection.execute)
                rows=db.baidu_results.rows(connection,task_id,q,include_duplicates,keyword) if (
                    platform=='baidu' and task_id is not None and db.baidu_results.has_snapshot(task_id)) else read(
                    'SELECT '+columns+' FROM '+source+' WHERE '+where+' ORDER BY p.id',args)
                for row in rows:
                    values=[MEDIA_PLATFORMS[platform]['label'],row['title'],row['content'],row['author'],row['published_at'] or '',row['source_url']]
                    writer.writerow(["'"+str(v) if str(v).lstrip(' \t\r\n').startswith(('=','+','-','@')) else v for v in values])
                    if buffer.tell()>=65536:
                        yield buffer.getvalue();buffer.seek(0);buffer.truncate(0)
                if buffer.tell(): yield buffer.getvalue()
        return StreamingResponse(generate(),media_type='text/csv; charset=utf-8',
                                 headers={'Content-Disposition':f'attachment; filename="{platform}-results.csv"'})

    from .media_related_api import create_router as create_related_router
    router.include_router(create_related_router(current_user,store))
    from .media_results_api import create_router as create_results_router
    router.include_router(create_results_router(current_user,store))
    from .opinion.api import create_router as create_opinion_router
    router.include_router(create_opinion_router(current_user,store))
    return router
