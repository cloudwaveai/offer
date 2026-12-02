"""Reuse the TV application's Feishu OAuth and existing member authorization.

Only identity requests leave this computer. Jobs, resumes and settings stay local.
No Feishu app secret is copied; a member token is validated by TV /auth/me.
"""
import hashlib
import threading
import time
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Header, HTTPException, Query

TV_BASE = 'https://tv.nebulaweb.top'


class OAIdentity:
    def __init__(self, *, transport=None, now=time.monotonic):
        self.transport=transport
        self.now=now
        self.pending={}
        self.cache={}
        self.revoked={}
        self.lock=threading.RLock()

    def request(self, method, path, **kwargs):
        try:
            with httpx.Client(base_url=TV_BASE,timeout=15,transport=self.transport) as client:
                response=client.request(method,path,**kwargs)
            if response.status_code in (401,403):
                raise HTTPException(response.status_code,'飞书登录已失效或成员无访问权限')
            response.raise_for_status()
            data=response.json()
            if not isinstance(data,dict):raise ValueError('invalid object')
            return data
        except (httpx.HTTPError,ValueError) as error:
            raise HTTPException(503,'无法连接飞书身份服务，请稍后重试') from error

    def sweep(self):
        now=self.now()
        for mapping,ttl in ((self.pending,300),(self.cache,15),(self.revoked,604800)):
            for key in list(mapping):
                if now-mapping[key]['at']>=ttl:del mapping[key]

    def status(self):
        data=self.request('GET','/auth/status')
        return {'feishu_ready':bool(data.get('feishu_ready'))}

    def start(self):
        with self.lock:
            self.sweep()
            if len(self.pending)>=8:raise HTTPException(429,'登录请求过多，请先取消已有请求')
            data=self.request('POST','/auth/feishu/start')
            state=data.get('state');url=data.get('url');p=urlsplit(url or '')
            if not isinstance(state,str) or not 24<=len(state)<=256 or p.scheme!='https' or p.netloc!='accounts.feishu.cn' or p.path!='/open-apis/authen/v1/authorize':
                raise HTTPException(502,'身份服务返回了无效的授权地址')
            self.pending[state]={'at':self.now()}
            return {'state':state,'url':url}

    def cancel(self,state):
        with self.lock:self.pending.pop(state,None)

    def poll(self,state):
        with self.lock:
            self.sweep()
            if state not in self.pending:raise HTTPException(410,'登录请求已失效，请重新登录')
            data=self.request('GET','/auth/feishu/poll',params={'state':state})
            if data.get('status')=='pending':return {'status':'pending'}
            self.pending.pop(state,None)
            if data.get('status')!='ok' or not isinstance(data.get('token'),str):
                return {'status':'error','error':'飞书授权未完成或账号无访问权限，请重新登录'}
            token=data['token'];user=self.member(token)
            return {'status':'ok','token':token,'user':user}

    def member(self,token):
        if not isinstance(token,str) or not token or len(token)>8192:raise HTTPException(401,'请先完成飞书登录')
        key=hashlib.sha256(token.encode()).hexdigest()
        with self.lock:
            self.sweep()
            if key in self.revoked:raise HTTPException(401,'已退出登录')
            if key in self.cache:return dict(self.cache[key]['user'])
            user=self.request('GET','/auth/me',headers={'Authorization':'Bearer '+token})
            if not user.get('id') or user.get('enabled') is not True or user.get('role') not in ('admin','super_admin'):
                raise HTTPException(403,'当前飞书成员无访问权限')
            public={name:user.get(name,'') for name in ('id','display_name','avatar','role')}
            if len(self.cache)>=128:self.cache.pop(next(iter(self.cache)))
            self.cache[key]={'at':self.now(),'user':public}
            return dict(public)

    def logout(self,token):
        if token:
            key=hashlib.sha256(token.encode()).hexdigest()
            with self.lock:
                self.cache.pop(key,None)
                if len(self.revoked)>=512:self.revoked.pop(next(iter(self.revoked)))
                self.revoked[key]={'at':self.now()}


def create_router(identity,dispatch,session=None,on_session=None):
    router=APIRouter(prefix='/api/desktop/auth')

    @router.get('/status')
    def status():return identity.status()

    @router.post('/start')
    def start():return identity.start()

    @router.get('/poll')
    def poll(state:str=Query(min_length=8,max_length=256)):
        result=identity.poll(state)
        if result.get('status')=='ok':
            if session:session.save(result['token'])
            if on_session:on_session(result['token'],result['user'])
        return result

    @router.delete('/pending')
    def cancel(state:str=Query(min_length=8,max_length=256)):
        identity.cancel(state);return {'success':True}

    @router.get('/me')
    def me(authorization:str=Header(default='')):
        token=authorization.removeprefix('Bearer ').strip()
        try:user=identity.member(token)
        except HTTPException as error:
            if error.status_code in (401,403) and session and session.invalidate(token):
                if on_session:on_session('',None)
                try:dispatch('desktop-authenticated',{'authenticated':False})
                except (KeyError,httpx.HTTPError):pass
            raise
        dispatch('desktop-authenticated',{'authenticated':True})
        return user

    @router.post('/logout')
    def logout(authorization:str=Header(default='')):
        token=authorization.removeprefix('Bearer ').strip()
        if session:
            if not session.invalidate(token): raise HTTPException(401,'当前会话不匹配')
        else: identity.member(token)
        identity.logout(token)
        if on_session:on_session('',None)
        dispatch('desktop-authenticated',{'authenticated':False})
        return {'success':True}

    return router
