"""Authenticated model configuration routes."""
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field


class ModelInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1,max_length=100)
    protocol: Literal['openai','anthropic'] = 'openai'
    base_url: str = Field(default='',max_length=2048)
    model: str = Field(default='',max_length=128)
    api_key: str = Field(default='',max_length=4096)
    clear_key: bool = False
    enabled: bool = True
    max_tokens: int | None = Field(default=None,ge=1,le=1000000)
    timeout: int | None = Field(default=None,ge=1,le=1800)


def create_router(current_user, store, on_change=None):
    router=APIRouter(prefix='/api/desktop/ai-models',dependencies=[Depends(current_user)])

    def call(method,*args):
        try: return method(*args)
        except KeyError: raise HTTPException(404,'模型配置不存在') from None
        except ValueError as error: raise HTTPException(409,str(error)) from None
        except OSError: raise HTTPException(503,'模型配置无法保存或读取，原配置仍保留') from None

    def changed():
        if on_change: on_change()

    @router.get('')
    def listing(page: int = Query(1,ge=1),page_size: int = Query(5,ge=5,le=20)):
        if page_size not in (5,10,20): raise HTTPException(422,'每页数量必须为 5、10 或 20')
        return call(store.list,page,page_size)

    @router.post('')
    def create(body:ModelInput):
        result=call(store.save,body.model_dump()); changed(); return result

    @router.put('/{key}')
    def update(key:str,body:ModelInput):
        result=call(store.save,body.model_dump(),key); changed(); return result

    @router.post('/{key}/activate')
    def activate(key:str):
        result=call(store.activate,key); changed(); return result

    @router.delete('/{key}')
    def remove(key:str):
        call(store.delete,key); changed(); return {'success':True}

    return router
