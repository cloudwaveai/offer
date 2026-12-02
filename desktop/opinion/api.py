from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator
from .service import OpinionService


class AutoInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    auto_enabled:StrictBool|None=None
    concurrency:int|None=Field(default=None,ge=1,le=4,strict=True)

    @model_validator(mode='after')
    def nonempty(self):
        if not self.model_fields_set or any(getattr(self,key) is None for key in self.model_fields_set):
            raise ValueError('请指定有效设置')
        return self


class ScopeInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    platform:Literal['weibo','douyin','toutiao','baidu']|None=None
    task_id:int|None=Field(default=None,ge=1)
    keyword:str=Field(default='',max_length=100)
    q:str=Field(default='',max_length=100)
    post_ids:list[StrictInt]|None=Field(default=None,min_length=1,max_length=1000)
    max_id:int|None=Field(default=None,ge=0,strict=True)
    recognition:Literal['all','recognized','unrecognized']|None=None

    @model_validator(mode='after')
    def positive_ids(self):
        if self.post_ids and any(i<1 for i in self.post_ids):raise ValueError('记录编号无效')
        return self


class AnalyseInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    task_id:int|None=Field(default=None,ge=1)
    force:StrictBool=True


def create_router(current_user,store):
    router=APIRouter(prefix='/analysis',dependencies=[Depends(current_user)])
    def service(db=Depends(store)):return OpinionService(db)
    def call(method,*args):
        try:return method(*args)
        except KeyError as error:raise HTTPException(404,str(error).strip("'")) from None
        except ValueError as error:raise HTTPException(409,str(error)) from None
        except OSError:raise HTTPException(503,'AI分析配置或任务保存失败，原数据仍保留') from None

    @router.get('/settings')
    def settings(svc=Depends(service)):return call(svc.overview)

    @router.put('/settings')
    def configure(body:AutoInput,svc=Depends(service)):return call(svc.configure,body.auto_enabled,body.concurrency)

    @router.post('/backfill/preview')
    def preview(body:ScopeInput,svc=Depends(service)):
        return call(svc.backfill.preview,body.model_dump(exclude_none=True))

    @router.post('/backfill')
    def backfill(body:ScopeInput,svc=Depends(service)):return call(svc.fill,body.model_dump(exclude_none=True))

    @router.post('/posts/{post_id}')
    def analyse(body:AnalyseInput,post_id:int=Path(ge=1),svc=Depends(service)):
        return call(svc.analyse,post_id,body.task_id,body.force)

    return router
