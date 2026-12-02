"""Baidu page-input orchestration and atomic page callbacks, without external CDP."""
from contextlib import suppress
import asyncio
import hashlib
import os
import random
import time

import httpx

from .media_collector import MediaPaused, MediaInputNotSent, MediaRisk, MediaTransport, MIN_ACTION_INTERVAL
from .media_parsers import safe_url
from .baidu_identity import evidence
from .media_options import baidu_page_count


class NativeBaiduSession:
    def __init__(self, task):
        self.task=task
        self.client=None
        self.lease=None

    async def __aenter__(self):
        port=int(os.environ['OFFER_CONTROL_PORT'])
        self.client=httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}',timeout=15,trust_env=False,
                                     headers={'Authorization':'Bearer '+os.environ['OFFER_CONTROL_TOKEN']})
        try:
            result=await self.call('start',{'keyword':self.task['keyword'],'task_id':self.task['id']})
            self.lease=result.get('lease')
            if not isinstance(self.lease,str) or not self.lease: raise MediaTransport('百度采集会话未建立')
            return self
        except BaseException:
            await self.client.aclose()
            raise

    async def call(self, action, payload=None):
        try:
            response=await self.client.post('/action/baidu-'+action,json=payload or {'lease':self.lease})
            if response.status_code==503:
                try: code=response.json().get('code')
                except (ValueError,AttributeError): code=None
                if code=='MEDIA_VERIFICATION': raise MediaRisk('检测到百度页面验证或访问限制，已停止')
                if code=='MEDIA_SAFETY_STOP': raise MediaTransport('百度页面安全检查未通过，已停止')
                if code=='BAIDU_INPUT_NOT_SENT':raise MediaInputNotSent('百度页面尚不可交互，未发送本次输入；任务已暂停')
            response.raise_for_status()
            body=response.json()
            if body.get('success') is not True or not isinstance(body.get('result'),dict):
                raise ValueError('invalid native response')
            return body['result']
        except (httpx.HTTPError,ValueError,TypeError) as error:
            raise MediaTransport('百度原生页面操作未获得有效应答，已停止；请检查平台页后手动重跑') from error

    async def __aexit__(self,*args):
        if self.lease:
            with suppress(MediaTransport): await self.call('release')
        if self.client: await self.client.aclose()


def source_records(rows,keyword,page):
    """Store the actual search snippet and original URL; never label a snippet as full text."""
    result=[]
    for index,row in enumerate(rows):
        url=safe_url(row.get('source_url'))
        title=str(row.get('title') or '').strip()
        snippet=str(row.get('snippet') or '').strip()
        if not url or not title: continue
        try:meta=evidence({'source_url':url,'url_aliases':row.get('url_aliases',[])})
        except ValueError:continue
        rank=row.get('position',index+1)
        result.append({**({'media':row['media']} if isinstance(row.get('media'),list) else {}),
                       'platform_id':hashlib.sha256(meta['key'].encode()).hexdigest(),'title':title,
                       'content':'\n'.join(dict.fromkeys(part for part in (title,snippet) if part)),
                       'author':str(row.get('author') or ''),'source_url':url,'published_at':None,
                       'content_scope':'search_snippet','search_keyword':keyword,'search_offset':page,
                       'url_aliases':meta['aliases'],'observed_urls':list(row.get('url_aliases',[]))[:12],'identity_version':1,
                       'search_rank':rank if type(rank) is int and 1<=rank<=1000 else None})
    return result


async def collect_baidu(task,on_batch,checkpoint,session_factory=NativeBaiduSession,action_guard=None,on_page=None):
    options=task['options']
    seen=set()
    page_count=baidu_page_count(options)

    def check(message=''):
        if not checkpoint(message): raise MediaPaused('已暂停，已保存结果保留')

    async def wait(seconds):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            check();await asyncio.sleep(min(1,max(0,end-time.monotonic())))

    async def read_page(session):
        deadline=time.monotonic()+45
        while time.monotonic()<deadline:
            check('正在读取百度搜索结果')
            snapshot=await session.call('read')
            if snapshot.get('state')=='risk': raise MediaRisk(snapshot.get('message') or '百度要求验证')
            if snapshot.get('state')=='failed': raise MediaTransport(snapshot.get('message') or '百度页面加载失败')
            if snapshot.get('state')=='ready' and (snapshot.get('rows') or snapshot.get('empty')): return snapshot
            if snapshot.get('state') not in ('ready','loading'): raise MediaTransport('百度页面状态无法识别，已停止')
            await wait(1)
        raise MediaTransport('45 秒内未识别到百度搜索结果，已停止；请打开平台页检查')

    check('正在通过内置浏览器打开百度搜索')
    context=session_factory(task)
    session=await action_guard.perform('search',context.__aenter__) if action_guard else await context.__aenter__()
    if action_guard:
        async def attention_check():
            check()
            # Local lease heartbeat only: no website reads, input or navigation.
            await session.call('touch')
        action_guard.attention_check=attention_check
    try:
        for page_number in range(page_count):
            snapshot=await read_page(session)
            records=source_records(snapshot.get('rows',[]),task['keyword'],snapshot.get('page',0))
            if snapshot.get('rows') and not records: raise MediaTransport('百度结果缺少有效标题或链接，已停止')
            batch=[];occurrences=[]
            for record in records:
                if record['platform_id'] not in seen:
                    seen.add(record['platform_id']);batch.append(record)
                occurrences.append(record)
            check()
            if on_page is not None: on_page(snapshot,occurrences)
            elif batch: on_batch(batch)
            check()
            if snapshot.get('empty') and not seen: return {'reason':'empty_search','watermark':''}
            final_reason='last_page' if not snapshot.get('next_url') else 'page_limit_reached' if page_number+1>=page_count else ''
            if final_reason:
                pending=any(item.get('status')!='saved' for row in snapshot.get('rows',[]) for item in row.get('media',[]))
                if pending and on_page is not None:
                    check('正在浏览百度末页并保存已显示图片')
                    operation=lambda:session.call('browse')
                    final=await action_guard.perform('scroll',operation) if action_guard else await operation()
                    if final.get('state')=='cooldown':
                        seconds=final.get('retry_after')
                        if not isinstance(seconds,(int,float)) or not 0<seconds<=MIN_ACTION_INTERVAL:raise MediaTransport('百度浏览间隔状态无效')
                        await wait(seconds+random.uniform(0,5));check();final=await session.call('browse')
                    if final.get('state')!='ready' or final.get('page')!=snapshot.get('page'):raise MediaTransport('百度末页浏览未确认，已停止')
                    check()
                    on_page(final,source_records(final.get('rows',[]),task['keyword'],final['page']))
                return {'reason':final_reason,'watermark':''}
            check('等待百度下一页（访问间隔至少120秒）')
            # Native host enforces the interval too; no replay after uncertain navigation.
            operation=lambda:session.call('next')
            result=await action_guard.perform('next_page',operation) if action_guard else await operation()
            if result.get('state')=='cooldown':
                seconds=result.get('retry_after')
                if not isinstance(seconds,(int,float)) or not 0<seconds<=MIN_ACTION_INTERVAL:
                    raise MediaTransport('百度翻页间隔状态无效，已停止')
                await wait(seconds+random.uniform(0,5))
                check('正在打开百度下一页')
                result=await session.call('next')
            if result.get('state')!='loading': raise MediaTransport('百度翻页未确认，已停止')
            previous=result.get('previous_page')
            if isinstance(previous,dict) and previous.get('rows') and on_page is not None:
                # Only enrich the just-observed task/page; no new visit or body version.
                check()
                on_page(previous,source_records(previous['rows'],task['keyword'],previous['page']))
    finally:
        if action_guard: action_guard.attention_check=None
        await context.__aexit__(None,None,None)

