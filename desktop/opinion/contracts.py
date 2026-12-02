import hashlib
import json
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator, model_validator
from ..media_assets import ASSET


def saved_images(row):
    media=(row.get('data') or {}).get('media') or row.get('media') or []
    return list(dict.fromkeys(item['asset_id'] for item in media if isinstance(item,dict)
        and item.get('status')=='saved' and ASSET.fullmatch(item.get('asset_id',''))))


def content_hash(row):
    parts=[row.get('title') or '',row.get('content') or '']
    images=saved_images(row)
    if images:parts.append(images)
    value=json.dumps(parts,ensure_ascii=False,separators=(',',':'))
    return hashlib.sha256(value.encode()).hexdigest()


class ImageEvidence(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    asset_id:str=Field(pattern=r'^[0-9a-f]{64}\.(png|jpg|gif|webp|avif)$')
    description:str=Field(min_length=1,max_length=400)

    @field_validator('description')
    @classmethod
    def nonblank(cls,value):
        if not value.strip():raise ValueError('图片证据不能为空')
        return value.strip()


class Judgement(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    relevance:Literal['insurance','unrelated','uncertain']
    tone:Literal['negative','neutral','positive','mixed','uncertain']
    is_negative:StrictBool
    risk_level:Literal['none','low','medium','high']
    categories:list[Literal['claims','sales','refund','terms','premium','service','privacy','compliance','solvency','scam','other']]=Field(max_length=4)
    summary:str=Field(min_length=1,max_length=300)
    reason:str=Field(min_length=1,max_length=1000)
    evidence:list[str]=Field(max_length=4)
    image_evidence:list[ImageEvidence]=Field(default_factory=list,max_length=4)
    actions:list[str]=Field(max_length=4)
    needs_review:StrictBool
    confidence:Literal['low','medium','high']

    @field_validator('summary','reason')
    @classmethod
    def nonblank(cls,value):
        if not value.strip():raise ValueError('结论不能为空')
        return value.strip()

    @field_validator('evidence','actions')
    @classmethod
    def strings(cls,values,info):
        limit=400 if info.field_name=='evidence' else 300
        if any(not value.strip() or len(value)>limit for value in values):raise ValueError('原句或建议长度无效')
        return list(dict.fromkeys(value.strip() for value in values))

    @model_validator(mode='after')
    def consistent(self):
        if self.is_negative:
            if self.relevance!='insurance' or self.risk_level=='none' or self.tone not in ('negative','mixed') or not (self.evidence or self.image_evidence):
                raise ValueError('负面结论缺少行业相关性、风险等级或原文证据')
        elif self.risk_level!='none':raise ValueError('非负面结论不能携带负面风险等级')
        return self


def validate_result(value,source):
    result=Judgement.model_validate(value)
    normal=lambda text:re.sub(r'\s+',' ',text).strip()
    text=normal((source.get('title') or '')+'\n'+(source.get('content') or ''))
    if any(normal(quote) not in text for quote in result.evidence):raise ValueError('AI证据无法在输入原文中定位')
    images={image['asset_id'] for image in source.get('images',[]) if isinstance(image,dict) and 'asset_id' in image}
    if any(image.asset_id not in images for image in result.image_evidence):raise ValueError('图片证据未引用本次实际输入的图片')
    return result.model_dump()


def validation_problem(error):
    """Only expose known contract fields or our own evidence errors, never output values."""
    labels={'relevance':'行业相关性','tone':'倾向','is_negative':'负面标记','risk_level':'风险等级',
        'categories':'问题分类','summary':'摘要','reason':'判定依据','evidence':'正文证据',
        'image_evidence':'图片证据','actions':'处理建议','needs_review':'复核标记','confidence':'判断把握'}
    if isinstance(error,ValidationError):
        issues=error.errors(include_input=False,include_context=False)
        field=next((labels[part] for part in issues[0]['loc'] if part in labels),'判定字段关系')
        return field+'不符合要求'
    return {'AI证据无法在输入原文中定位':'正文证据无法在原文中定位',
        '图片证据未引用本次实际输入的图片':'图片证据引用了未发送的图片'}.get(str(error),'判定结果格式不符合要求')


def input_snapshot(row):
    data=row.get('data') or {}
    body=str(row.get('content') or '')
    result={key:row.get(key) for key in ('platform','platform_id','title','author','source_url','published_at')} | {
        'content':body[:24000],'content_scope':data.get('content_scope','未注明'),
        'truncated':len(body)>24000,'original_length':len(body)}
    images=saved_images(row)
    if images:result['images']=[{'asset_id':asset} for asset in images]
    media=data.get('media') or row.get('media') or []
    missing=sum(isinstance(item,dict) and item.get('status')!='saved' for item in media)
    if missing:result['missing_images']=missing
    return result
