"""Authenticated Electron host actions. Desktop mode has no debugger URLs or sockets."""
import asyncio
from collections import deque
import json
import os

import httpx

METHODS = {
    'Offer.douyinSearchForm':'douyin-search-form',
    'Offer.toutiaoSearchStatus':'toutiao-search-status',
    'Offer.mediaAssets':'media-assets',
    'Network.enable':'capture-enable', 'Network.getResponseBody':'response-body',
    'DOM.enable':'dom-enable', 'DOM.getDocument':'dom-root', 'DOM.performSearch':'dom-search',
    'DOM.getSearchResults':'dom-results', 'DOM.discardSearchResults':'dom-discard',
    'DOM.getOuterHTML':'dom-html', 'DOM.getBoxModel':'dom-box', 'Page.enable':'page-enable',
    'Page.getLayoutMetrics':'viewport', 'Page.navigate':'navigate',
    'Input.dispatchMouseEvent':'mouse', 'Input.dispatchKeyEvent':'key', 'Input.insertText':'text',
}


class ElectronHostError(RuntimeError): pass
class ElectronSafetyError(ElectronHostError):
    not_sent=True


async def host_request(client, action, payload, timeout=15):
    response=await client.post('/action/'+action,json=payload,timeout=timeout)
    if response.status_code==503:
        try: code=response.json().get('code')
        except (ValueError,AttributeError): code=None
        if code=='MEDIA_VERIFICATION': raise ElectronSafetyError('检测到平台验证或访问限制，已停止；需人工处理后检查')
        if code=='MEDIA_SAFETY_STOP': raise ElectronHostError('页面或安全检查状态异常，已停止；未自动重试')
    response.raise_for_status()
    body=response.json()
    if not isinstance(body,dict) or body.get('success') is not True or not isinstance(body.get('result'),dict):
        raise ElectronHostError('Electron 宿主应答无效')
    return body['result']


def host_client():
    port=int(os.environ['OFFER_CONTROL_PORT'])
    return httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}',trust_env=False,timeout=15,
                             headers={'Authorization':'Bearer '+os.environ['OFFER_CONTROL_TOKEN']})


async def browser_info(role='recruit'):
    async with host_client() as client:
        return await host_request(client,'browser-info',{'role':role})


class ElectronConnection:
    """Small compatibility boundary: original parsers/flows keep their data contracts."""
    def __init__(self,role,*,search_only=False):
        self.role=role;self.client=None;self.lease=None;self.target_id='native:'+role
        self.search_only = search_only
        self.events=deque();self.closed=False
        self.failure_kind=''

    async def __aenter__(self):
        self.client=host_client()
        try:
            payload = {'role': self.role}
            if self.search_only:
                payload['mode'] = 'search-only'
            result=await host_request(self.client,'browser-open',payload)
            self.lease=result['lease']
            if not isinstance(self.lease,str) or not self.lease: raise ElectronHostError('Electron 会话凭据无效')
            if result.get('target',{}).get('id')!=self.target_id: raise ElectronHostError('Electron 页面归属不一致')
            self.initial_url = result['target'].get('url', '')
            return self
        except BaseException:
            await self.close();raise

    async def __aexit__(self,*args): await self.close()

    async def command(self,method,params=None,timeout=15):
        if method not in METHODS: raise ElectronHostError('不支持的宿主操作: '+method)
        try:
            return await host_request(self.client,'browser-command',{'role':self.role,'lease':self.lease,
                                      'op':METHODS[method],'args':params or {}},max(15,timeout))
        except (httpx.HTTPError,ValueError,KeyError) as error:
            # Mutations are never replayed: missing acknowledgement is not proof of no effect.
            raise ElectronHostError('Electron 页面操作失败，已停止且不会自动重试') from error

    def convert(self,event):
        kind=event.get('type');rid=event.get('id')
        if kind=='document': return {'method':'Network.requestWillBeSent','params':{'requestId':rid,'type':'Document','request':{'url':event['url']}}}
        if kind=='response': return {'method':'Network.responseReceived','params':{'requestId':rid,'response':{
            'url':event['url'],'status':event.get('status',200),'mimeType':event.get('mime','application/json')}}}
        if kind=='finished': return {'method':'Network.loadingFinished','params':{'requestId':rid}}
        if kind=='failed': return {'method':'Network.loadingFailed','params':{'requestId':rid}}
        if kind=='navigation': return {'method':'Page.frameNavigated','params':{'frame':{'url':event['url']}}}
        if kind=='gone': return {'method':'Target.targetCrashed','params':{'targetId':self.target_id,'message':event.get('message','')}}
        raise ElectronHostError('无法识别的宿主事件')

    async def recv(self):
        while not self.closed:
            if self.events: return json.dumps(self.events.popleft())
            try: result=await host_request(self.client,'browser-poll',{'role':self.role,'lease':self.lease})
            except ElectronSafetyError:
                self.failure_kind='verification';raise
            except Exception:
                self.failure_kind='control';raise
            events=result.get('events')
            if not isinstance(events,list) or len(events)>512: raise ElectronHostError('宿主事件队列无效')
            self.events.extend(self.convert(event) for event in events)
        raise ElectronHostError('Electron 会话已关闭')

    async def close(self):
        if self.closed: return
        self.closed=True
        try:
            if self.client and self.lease:
                try: await host_request(self.client,'browser-release',{'role':self.role,'lease':self.lease})
                except (httpx.HTTPError,ValueError,ElectronHostError): pass
        finally:
            if self.client: await self.client.aclose()
            self.events.clear()
