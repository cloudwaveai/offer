"""Authenticated boundary for the local prompt library."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field


class PromptInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=100)
    scene: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=20000)


class BindingInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    prompt_id: str | None = Field(default=None, max_length=64)


def create_router(current_user, factory=None):
    from app.ai_prompts import library, SCENES
    router = APIRouter(prefix='/api/desktop/ai-prompts', dependencies=[Depends(current_user)])
    factory = factory or library

    def call(method, *args):
        try: return method(*args)
        except KeyError: raise HTTPException(404, '提示词不存在') from None
        except ValueError as error: raise HTTPException(409, str(error)) from None
        except OSError: raise HTTPException(503, '提示词无法保存，原配置仍保留') from None

    @router.get('')
    def listing(page: int = Query(1,ge=1), page_size: int | None = Query(None,ge=5,le=20)):
        if page_size is not None and page_size not in (5,10,20): raise HTTPException(422,'每页数量必须为 5、10 或 20')
        data=call(factory().snapshot)
        scenes={**SCENES, **{item['scene']:item['scene'] for item in data['items'] if item['scene'] not in SCENES}}
        if page_size is None: return {**data,'scenes':scenes}
        total=len(data['items']); page=min(page,max(1,(total+page_size-1)//page_size)); start=(page-1)*page_size
        return {**data,'items':data['items'][start:start+page_size],'scenes':scenes,
                'total':total,'page':page,'page_size':page_size}

    @router.post('')
    def create(body: PromptInput): return call(factory().save, body.name, body.scene, body.content)

    @router.put('/{key}')
    def update(key: str, body: PromptInput): return call(factory().save, body.name, body.scene, body.content, key)

    @router.delete('/{key}')
    def remove(key: str):
        call(factory().delete, key)
        return {'success': True}

    @router.put('/bindings/{scene}')
    def bind(scene: str, body: BindingInput): return call(factory().bind, scene, body.prompt_id)

    return router
