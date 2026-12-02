"""Bounded source searches using the existing DOM/Input/passive Network session."""
import asyncio
from datetime import datetime, timezone, timedelta
import base64
import json
import random
import time
from urllib.parse import urlencode, quote, urlsplit, parse_qs, unquote, urljoin, urlunsplit

from bs4 import BeautifulSoup

from crawler.safe_session import SafeSession
from .media_parsers import parse_response, parse_dom, page_problem
from .media_legacy import entity
from .media_safety import SafetyPause
from .platforms import PLATFORMS, platform_url_allowed


class MediaPaused(Exception): pass
class MediaInputNotSent(MediaPaused):
    not_sent=True
class MediaRisk(Exception): pass
class MediaTransport(Exception): pass

MIN_ACTION_INTERVAL = 120
MAX_SCROLLS = 9


def search_url(platform,keyword):
    if platform=='douyin': return 'https://www.douyin.com/search/'+quote(keyword,safe='')+'?type=general'
    if platform=='weibo': return 'https://m.weibo.cn/p/index?'+urlencode({'containerid':'100103type=61&q='+keyword+'&t=0'})
    if platform=='toutiao': return 'https://so.toutiao.com/search?'+urlencode({'keyword':keyword,'dvpf':'pc','source':'input'})
    if platform=='baidu': return 'https://www.baidu.com/s?'+urlencode({'wd':keyword})
    raise ValueError('未知平台')


def response_matches(platform,url):
    host=urlsplit(url).hostname or '';path=urlsplit(url).path
    if not platform_url_allowed(platform,url): return False
    if platform=='douyin': return path.startswith('/aweme/v1/web/general/search/') or path.startswith('/aweme/v1/web/search/item/')
    if platform=='weibo': return path.endswith('/api/container/getIndex')
    if platform=='toutiao': return 'search' in path and ('stream' in path or 'api' in path)
    return False


def search_page_matches(platform,url,keyword):
    if not platform_url_allowed(platform,url): return False
    parsed=urlsplit(url);query=parse_qs(parsed.query)
    if platform == 'douyin':
        path = unquote(parsed.path).rstrip('/')
        return path in ('/search/' + keyword, '/jingxuan/search/' + keyword)
    if platform=='weibo': return 'q='+keyword+'&' in (query.get('containerid',[''])[0]+'&')
    if platform=='toutiao': return query.get('keyword')==[keyword]
    if platform=='baidu': return query.get('wd')==[keyword]
    return False


class SearchSession(SafeSession):
    def __init__(self,platform,target,endpoint):
        self.platform=platform;self.payloads=[];self.risk='';self.url='';self.parse_errors=0;self.response_problem='';self.transport_problem=''
        super().__init__(target,lambda url:response_matches(platform,url),self.receive,endpoint=endpoint,
                         navigation_validator=lambda url:platform_url_allowed(platform,url))
        self.max_message_size=32*1024*1024
        self._body_task_limit=4

    async def _send(self,method,params,timeout,session_id):
        if method=='Network.enable':
            params={**(params or {}),'maxTotalBufferSize':16*1024*1024,'maxResourceBufferSize':4*1024*1024}
        result=await super()._send(method,params,timeout,session_id)
        if result is None or (result.get('__error__') and method!='DOM.getBoxModel'):
            raise MediaTransport('页面操作未获得有效应答，已停止；请检查平台页后手动重跑')
        if method=='Page.navigate' and result.get('errorText'):
            raise MediaTransport('搜索页面加载失败：'+result['errorText'])
        return result

    async def _fetch_body(self,request_id,url):
        try:
            result=await self._session_cmd('Network.getResponseBody',{'requestId':request_id})
            body=result.get('body','')
            if result.get('base64Encoded'): body=base64.b64decode(body).decode('utf-8')
            self.receive(url,body)
        except Exception:
            self.transport_problem='搜索响应读取失败，已停止；请检查平台页后手动重跑'

    def receive(self,url,body):
        try: payload=json.loads(body)
        except (ValueError,TypeError):
            if self.platform=='douyin':
                self.response_problem='抖音搜索响应不是可读取的 JSON';self.parse_errors+=1;return
            self.transport_problem='搜索响应无法读取，请查看平台页';return
        if not isinstance(payload,dict): return
        code=payload.get('status_code',payload.get('code'))
        if self.platform=='weibo' and payload.get('ok') in (0,'0',False):
            message=str(payload.get('msg') or payload.get('message') or '')
            if any(word in message for word in ('登录','验证','频繁','异常','访问限制')):
                self.risk='微博要求登录、验证或限制访问';return
        if code not in (None,0,'0',200,'200') or payload.get('status_msg') in ('blocked','verify'):
            self.risk='平台拒绝了本次搜索，请查看平台页';return
        try:
            rows=parse_response(self.platform,payload)
            if len(self.payloads)+len(rows)>1000:
                self.risk='待处理搜索结果超出上限，已保存进度后停止';return
            self.payloads.extend(rows)
        except (ValueError,TypeError,KeyError,OverflowError): self.parse_errors+=1

    def _dispatch_event(self,event):
        if event.get('sessionId') not in (None,self._session_id): return
        p=event.get('params',{})
        if event.get('method')=='Page.frameNavigated' and not p.get('frame',{}).get('parentId'):
            self.url=p.get('frame',{}).get('url',self.url)
        if event.get('method')=='Page.navigatedWithinDocument': self.url=p.get('url',self.url)
        if event.get('method')=='Network.responseReceived':
            response=p.get('response',{})
            if response_matches(self.platform,response.get('url','')) and response.get('status') in (401,403,429):
                self.risk='平台返回登录、验证或访问限制'
        super()._dispatch_event(event)

    async def html(self):
        if not await self._refresh_doc(): raise RuntimeError('页面尚未就绪，未继续操作')
        html=await self._node_html(self._doc_root)
        if not html: raise RuntimeError('无法读取平台页面，未继续操作')
        return html

    async def search_form(self):
        return await self._native.command('Offer.douyinSearchForm', {})

    async def _refresh_doc(self):
        # Media pages use their main document; avoid serializing the entire DOM before outerHTML.
        result=await self._session_cmd('DOM.getDocument',{'depth':0})
        self._doc_root=(result.get('root') or {}).get('nodeId')
        return bool(self._doc_root)

    async def viewport_size(self):
        metrics=await self._session_cmd('Page.getLayoutMetrics',{})
        self.last_viewport=metrics
        viewport=(metrics or {}).get('cssVisualViewport') or (metrics or {}).get('layoutViewport') or {}
        width=viewport.get('clientWidth',viewport.get('width',0))
        height=viewport.get('clientHeight',viewport.get('height',0))
        if not all(isinstance(value,(int,float)) and 0<value<=16384 for value in (width,height)):
            raise MediaTransport('平台页面视口不可用，已保留结果并停止；请展开软件中的平台页，不会自动重试')
        return {'width':round(width),'height':round(height)}


def stamp(value):
    if not value: return None
    try:
        parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        if parsed.tzinfo is None: parsed=parsed.replace(tzinfo=timezone(timedelta(hours=8)))
        return parsed.timestamp()
    except (ValueError,TypeError): return None


async def advance_results(session, platform, html, keyword, perform=None, *, check=None, pause=None, on_view=None):
    """Click the observed visible page link; scroll normally until it is visible."""
    if platform == 'weibo':
        from .weibo_browse import browse_loaded
        return await browse_loaded(session, keyword, perform, check=check, pause=pause, on_view=on_view)
    async def act(kind, operation):
        return await perform(kind, operation) if perform else await operation()
    if platform=='toutiao':
        for anchor in html.select('a[href]'):
            label=anchor.get_text(' ',strip=True)
            if not label or len(label)>20 or '下一页' not in label: continue
            if anchor.get('aria-disabled')=='true' or any('disabled' in value.lower() for value in anchor.get('class',[])): continue
            href=anchor['href'];next_url=urljoin(session.url,href)
            parsed=urlsplit(next_url)
            if parsed.scheme=='http' and parsed.hostname in ('so.toutiao.com','sou.toutiao.com') and parsed.path=='/search':
                next_url=urlunsplit(('https',parsed.netloc,parsed.path,parsed.query,parsed.fragment))
            if not search_page_matches(platform,next_url,keyword): continue
            current=urlsplit(session.url);target=urlsplit(next_url)
            identity=lambda url:(url.scheme,url.netloc,url.path,sorted(parse_qs(url.query).items()))
            if identity(current)==identity(target): continue
            current_query=parse_qs(current.query);target_query=parse_qs(target.query)
            cursor={key:target_query[key] for key in ('page_num','offset','page','cursor','pn')
                    if key in target_query and target_query[key]!=current_query.get(key)}
            if not cursor: continue
            invalid=False
            for key,values in cursor.items():
                previous=current_query.get(key,['0'])
                if len(values)!=1 or not values[0] or len(values[0])>500: invalid=True;break
                if key!='cursor' and (not values[0].isdigit() or len(previous)!=1 or
                        not previous[0].isdigit() or int(values[0])<=int(previous[0])):
                    invalid=True;break
            if invalid: continue
            center=await session.find_center('a[href='+json.dumps(href,ensure_ascii=False)+']',contains_text='下一页')
            viewport=await session.viewport_size()
            if not center or not (0<center['x']<viewport['width'] and 0<center['y']<viewport['height']):
                break
            async def click_next():
                if not search_page_matches(platform,session.url,keyword): raise MediaTransport('等待期间搜索页已变化，未继续点击')
                current=parse_qs(urlsplit(session.url).query)
                if any(current.get(key)==value for key,value in cursor.items()): raise MediaTransport('等待期间页码已变化，未重复点击')
                target=await session.find_center('a[href='+json.dumps(href,ensure_ascii=False)+']',contains_text='下一页')
                size=await session.viewport_size()
                if not target or not (0<target['x']<size['width'] and 0<target['y']<size['height']):
                    raise MediaTransport('等待期间下一页按钮已变化或被遮挡，已停止')
                session.pending_pagination_cursor=cursor
                await session.real_click(target['x'],target['y'])
            await act('next_page',click_next)
            return 'next_page'
    async def scroll_current():
        if not search_page_matches(platform,session.url,keyword): raise MediaTransport('等待期间搜索页已变化，未继续滚动')
        viewport=await session.viewport_size()
        session.pending_scroll=getattr(session,'last_viewport',None)
        await session.wheel_scroll(viewport['width']*.55,min(600,viewport['height']-100),random.uniform(450,650))
    await act('scroll',scroll_current)
    return 'scroll'


async def collect(task,target,endpoint,on_batch,checkpoint,session_factory=SearchSession,action_guard=None):
    platform=task['platform'];options=task['options'];seen=set();matched=set();newest=[];started=time.monotonic();empty=0
    media_records = {}
    if platform=='baidu': raise ValueError('百度使用 Electron 原生采集，请通过桌面任务队列运行')
    since=stamp(options.get('since')) if platform=='weibo' or (platform=='douyin' and options.get('sort',2)==2) else None
    limit=min(MAX_SCROLLS,max(0,options.get('max_scrolls',2)))
    async with session_factory(platform,target,endpoint) as session:
        async def check(message=''):
            if not checkpoint(message): raise MediaPaused('已暂停，已保存结果保留')
            if session.risk: raise MediaRisk(session.risk)
            if getattr(session,'transport_problem',''): raise MediaTransport(session.transport_problem)
            if session.target_gone:
                if getattr(getattr(session,'_native',None),'failure_kind','')=='verification':
                    raise MediaRisk('检测到平台验证或访问限制，已停止；需人工处理')
                raise MediaTransport('平台页面或控制连接已中断，已停止；不会自动重试')
            if message.startswith('正在应用抖音筛选') or message in ('正在滚动或翻页','准备点击抖音筛选项','正在核对图片页面'):
                current=await session.html()
                problem,warning=page_problem(current,session.url)
                if problem: raise MediaRisk(warning)
                if not search_page_matches(platform,session.url,task['keyword']):
                    raise MediaRisk('搜索页面已变化，未继续执行页面操作')
                if platform=='douyin' and getattr(session,'response_problem','') and not parse_dom(platform,current):
                    raise MediaTransport('搜索响应无法读取且当前页没有可识别的结果，未继续操作')
        async def pause(seconds, phase='等待页面稳定后读取'):
            until=time.monotonic()+seconds
            while time.monotonic()<until:
                remaining=max(0,until-time.monotonic())
                message=f'{phase}，剩余不超过 {(int(remaining)//15+1)*15} 秒' if seconds>=60 else ''
                await check(message);await asyncio.sleep(min(1,max(0,until-time.monotonic())))
        def unfinished_media():
            return [row for row in media_records.values() if any(item.get('status')!='saved' for item in row.get('media',[]))]
        async def finish(reason,watermark='',browse_tail=False):
            if browse_tail and unfinished_media():
                from .weibo_browse import finish_loaded_media
                await finish_loaded_media(session,task['keyword'],action_guard.perform if action_guard else None,
                    check,pause,save_browsed_images,unfinished_media)
            pending=unfinished_media()
            if pending:
                from .media_assets import archive_media
                await check('正在核对图片页面');await pause(.5)
                deadline=time.monotonic()+5
                await archive_media(pending,lambda args:session._native.command('Offer.mediaAssets',args),
                                    allow_capture=lambda:time.monotonic()<deadline)
                on_batch(pending);await check('正在核对图片页面')
            return {'reason':reason,'watermark':watermark}
        async def save_browsed_images():
            pending = unfinished_media()
            if pending and getattr(session, '_native', None):
                from .media_assets import archive_media
                deadline = time.monotonic() + 3
                await archive_media(pending, lambda args:session._native.command('Offer.mediaAssets', args),
                                    allow_capture=lambda:time.monotonic()<deadline)
                on_batch(pending)
        if action_guard: action_guard.attention_check=check
        await check('正在打开关键词搜索页')
        if platform == 'douyin':
            if not session.url and getattr(session, '_native', None):
                session.url = session._native.initial_url
            operation = lambda: submit_douyin_search(session, task['keyword'], pause, check)
        else:
            operation=lambda:session._session_cmd('Page.navigate',{'url':search_url(platform,task['keyword'])})
        await action_guard.perform('search',operation) if action_guard else await operation()
        await pause(MIN_ACTION_INTERVAL,'等待首次读取')
        html=await session.html();problem,message=page_problem(html,session.url)
        if problem: raise MediaRisk(message)
        if not search_page_matches(platform,session.url,task['keyword']):
            raise MediaRisk('搜索页面已变化，请检查平台页后手动重跑')
        if platform=='douyin':
            if getattr(session,'response_problem','') and not parse_dom(platform,html):
                raise MediaTransport('搜索响应无法读取且当前页没有可识别的结果，未继续操作')
            await apply_douyin_filters(session,options,pause,check,**({'action_guard':action_guard} if action_guard else {}))
        for step in range(limit+1):
            await check('正在读取搜索结果')
            html=BeautifulSoup(await session.html(),'html.parser');problem,message=page_problem(html,session.url)
            if problem: raise MediaRisk(message)
            if not search_page_matches(platform,session.url,task['keyword']):
                raise MediaRisk('搜索页面已变化，请检查平台页后手动重跑')
            expected=getattr(session,'pending_pagination_cursor',None)
            if expected:
                current_query=parse_qs(urlsplit(session.url).query)
                if any(current_query.get(key)!=value for key,value in expected.items()):
                    raise MediaTransport('下一页尚未确认，已停止且不会重复导航')
                session.pending_pagination_cursor=None
            dom_rows=parse_dom(platform,html)
            if expected and not dom_rows and not session.payloads:
                text=html.get_text(' ',strip=True)
                if any(value in text for value in ('没有找到相关','未找到相关','暂无搜索结果','抱歉，没有找到')):
                    return {'reason':'no_more_results','watermark':''}
                raise MediaTransport('下一页已打开但未识别到搜索结果，已保留进度并停止；不会自动重登或重复翻页')
            using_cards=platform=='douyin' and bool(getattr(session,'response_problem',''))
            if using_cards and not dom_rows:
                raise MediaTransport('搜索响应无法读取且当前页没有可识别的结果，已停止')
            rows=dom_rows if using_cards else session.payloads+dom_rows
            session.payloads.clear()
            batch=[];page_times=[];unknown_time=False
            for row in rows:
                if len(matched)>=options.get('max_items',40):break
                pid=row.get('platform_id')
                if not pid or pid in seen: continue
                seen.add(pid)
                timestamp=stamp(row.get('published_at'))
                if timestamp: page_times.append(timestamp)
                else: unknown_time=True
                if since and timestamp and timestamp<=since:
                    continue
                if row.get('published_at'): newest.append(row['published_at'])
                batch.append({**row,'search_step':step,'search_keyword':task['keyword'],
                              'capture_mode':'visible_card' if row.get('content_scope')=='search_card' else 'observed_response'})
                content=str(row.get('content') or row.get('title') or '').strip()
                if (content or row.get('media')) and row.get('source_url') and (not options.get('strict_entity',True) or
                        entity.match_company(content,task['keyword'],options.get('aliases',[]))):
                    matched.add(pid)
                if len(matched)>=options.get('max_items',40): break
            pending_media = []
            if platform == 'weibo' and getattr(session, '_native', None):
                from .media_assets import archive_media
                pending_media = [row for pid,row in media_records.items() if pid not in {item['platform_id'] for item in batch}
                                 and any(item.get('status') != 'saved' for item in row.get('media', []))]
                for row in batch:
                    if row.get('media') and row['platform_id'] in matched: media_records[row['platform_id']] = row
                await archive_media(batch + pending_media, lambda args: session._native.command('Offer.mediaAssets', args))
            if batch or pending_media: on_batch(batch + pending_media)
            empty=0 if batch else empty+1
            before=getattr(session,'pending_scroll',None)
            session.pending_scroll=None
            if before and not batch:
                after=await session._session_cmd('Page.getLayoutMetrics',{})
                a=before.get('scrollState',{});b=after.get('scrollState',{})
                if (a.get('containerId') and a.get('containerId')==b.get('containerId') and
                    all(a.get(key)==b.get(key) for key in ('top','height','total'))):
                    if seen and b.get('atEnd') is True:
                        return await finish('no_more_results')
                    raise MediaTransport('滚动后页面位置和结果均未变化，已停止；不会重复盲滚')
            if since and page_times and not unknown_time and all(value<=since for value in page_times):
                return await finish('watermark_reached',max(newest,key=lambda v:stamp(v) or 0) if newest else '')
            if len(matched)>=options.get('max_items',40):
                return await finish('target_reached',browse_tail=step<limit and time.monotonic()-started<=1800)
            if platform=='douyin':
                for marker in html.select('.nU717OFZ,[data-e2e="search-result-end"],[data-e2e="search-no-more"]'):
                    label=marker.get_text(' ',strip=True)
                    if label not in ('暂时没有更多了','没有更多了','没有更多结果'):continue
                    if marker.find_parent(id=lambda value:bool(value and value.startswith('waterfall_item_'))):continue
                    if await session.find_center('.nU717OFZ,[data-e2e="search-result-end"],[data-e2e="search-no-more"]',exact_text=label):
                        return {'reason':'no_more_results' if seen else 'empty_search','watermark':''}
            text=html.get_text(' ',strip=True)
            if not seen and any(word in text for word in ('没有找到相关','未找到相关','暂无搜索结果','抱歉，没有找到')):
                return {'reason':'empty_search','watermark':''}
            if empty>=3:
                if not seen: raise RuntimeError('未识别到搜索结果，请打开平台页检查登录、验证或页面结构')
                metrics=await session._session_cmd('Page.getLayoutMetrics',{})
                scroll=metrics.get('scrollState',{}) if metrics else {}
                if scroll.get('canScroll') is True and scroll.get('atEnd') is False:
                    empty=0
                else:
                    return await finish('no_more_results')
            if step==limit or time.monotonic()-started>1800:
                if not seen: raise RuntimeError('未识别到搜索结果，请打开平台页检查登录、验证或页面结构')
                return await finish('bounded_limit')
            await check('正在滚动或翻页')
            advanced = await advance_results(session,platform,html,task['keyword'],action_guard.perform if action_guard else None,
                **({'check':check,'pause':pause,'on_view':save_browsed_images} if platform=='weibo' else {}))
            if advanced == 'no_more_results':
                return await finish('no_more_results')
            await check('等待下一次读取（访问间隔至少120秒）')
            await pause(random.uniform(MIN_ACTION_INTERVAL,MIN_ACTION_INTERVAL+15),'等待下一次读取')


async def submit_douyin_search(session, keyword, pause, check, *, inspect_page=None, resubmit=False):
    if session.url in ('', 'about:blank'):
        await session._session_cmd('Page.navigate', {'url': PLATFORMS['douyin']['home']})
        for _ in range(12):
            if platform_url_allowed('douyin', session.url):
                break
            await pause(.5)
    if not platform_url_allowed('douyin', session.url):
        raise MediaTransport('抖音页面尚未就绪')

    async def check_page():
        await check()
        if inspect_page is not None:
            await inspect_page()
            return
        problem, message = page_problem(await session.html(), session.url)
        if problem:
            raise MediaRisk(message)

    await check_page()
    if not resubmit and search_page_matches('douyin', session.url, keyword):
        return
    for attempt in range(12):
        form = await session.search_form()
        if form.get('field'):
            break
        if attempt < 11:
            await pause(.5)
            await check_page()
    if not form.get('field'):
        raise MediaTransport('未找到可用的抖音搜索框')
    await session.real_click(**form['field'], click_count=3 if form['value'] else 1)
    await pause(.5)
    for index, char in enumerate(keyword):
        form = await session.search_form()
        if not form.get('focused') or (form['value'] != keyword[:index] and not (index == 0 and form['selected'])):
            raise MediaTransport('抖音搜索框焦点或内容已变化，已停止输入')
        await session._session_cmd('Input.insertText', {'text': char})
        await pause(.5)
    await check_page()
    form = await session.search_form()
    if not form.get('focused') or form.get('value') != keyword or not form.get('button'):
        raise MediaTransport('未能确认抖音搜索词或搜索按钮，已停止提交')
    await session.real_click(**form['button'])
    for _ in range(12):
        await pause(.5)
        await check_page()
        if search_page_matches('douyin', session.url, keyword):
            return
    raise SafetyPause('search_page_unconfirmed', '已点击搜索，未确认进入对应结果页，本次任务已暂停')


async def apply_douyin_filters(session,options,pause,check,action_guard=None,labels=None):
    # A plain keyword page already uses comprehensive ordering. Avoid opening a
    # filter panel when the caller only asked for the default search.
    wanted=[] if options.get('sort',2)==0 else [{1:'最多点赞',2:'最新发布'}[options.get('sort',2)]]
    if options.get('publish_time',0): wanted.append({1:'一天内',7:'一周内',180:'半年内'}[options['publish_time']])
    wanted.extend(label for key,label in [('duration',{'0-1':'1分钟以下','1-5':'1-5分钟','5-10000':'5分钟以上'}.get(options.get('duration'))),
                                        ('scope',{'follow':'关注的人','watched':'最近看过','unwatched':'还未看过'}.get(options.get('scope'))),
                                        ('content_type',{'video':'视频','note':'图文'}.get(options.get('content_type')))] if label)
    if labels is not None: wanted=labels
    async def wait_option(label,selected=False):
        selector='[class*="eXMmo3JR"]'+('[class*="sDNqBVWH"]' if selected else '')
        for attempt in range(11):
            center=await session.find_center(selector,exact_text=label)
            if center: return center
            if attempt<10: await pause(.5)
        return None
    for label in wanted:
        # The hover and the following single selection form one bounded filter
        # action. No artificial mouse paths or retries are generated.
        if action_guard:
            await action_guard.perform('filter',lambda:apply_douyin_filters(session,options,pause,check,labels=[label]))
            continue
        await check('正在应用抖音筛选：'+label)
        center=await session.find_center('[class*="jjU9T0dQ"]')
        if not center: raise RuntimeError('无法定位抖音筛选按钮，已停止，请查看平台页')
        await session._session_cmd('Input.dispatchMouseEvent',{'type':'mouseMoved','x':center['x'],'y':center['y']})
        await pause(1)
        center=await wait_option(label)
        if not center: raise RuntimeError('无法定位抖音筛选项：'+label+'，已停止')
        if await session.find_center('[class*="eXMmo3JR"][class*="sDNqBVWH"]',exact_text=label):
            continue
        await check('准备点击抖音筛选项')
        session.payloads.clear()
        await session.real_click(center['x'],center['y']);await pause(MIN_ACTION_INTERVAL)
        selected=await session.find_center('[class*="eXMmo3JR"][class*="sDNqBVWH"]',exact_text=label)
        if not selected:
            # Some versions hide the panel on selection; inspect its state after reopening.
            button=await session.find_center('[class*="jjU9T0dQ"]')
            if button:
                await session._session_cmd('Input.dispatchMouseEvent',{'type':'mouseMoved','x':button['x'],'y':button['y']})
                await pause(1)
                selected=await wait_option(label,selected=True)
        if not selected: raise RuntimeError('无法确认抖音筛选已生效：'+label+'，已停止')
