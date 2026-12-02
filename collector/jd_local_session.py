"""本地 JD 调研会话：单连接、页面只读及受控 UI 操作，无 Runtime/导航/请求重放。"""
import asyncio
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import threading
import time
from zoneinfo import ZoneInfo
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

import httpx
import websockets
from bs4 import BeautifulSoup
from jd_evidence import sanitize

ROOT = Path(os.environ['LOCALAPPDATA']) / 'OfferJd'
ROOT.mkdir(parents=True, exist_ok=True)
OUT = Path(os.environ.get('OFFER_JD_OUTPUT') or ROOT / ('research-' + datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d')))
OUT.mkdir(parents=True, exist_ok=True)
SECRET = secrets.token_hex(32)
ALLOWED = {'Target.attachToTarget', 'Network.enable', 'Network.getResponseBody',
           'DOM.getDocument', 'DOM.getOuterHTML', 'DOM.querySelectorAll', 'DOM.getBoxModel',
           'Input.dispatchMouseEvent', 'Input.insertText', 'Input.dispatchKeyEvent',
           'Page.enable', 'Page.getLayoutMetrics', 'Page.captureScreenshot'}
READ_COMMANDS = {'DOM.getDocument', 'DOM.getOuterHTML', 'DOM.querySelectorAll', 'DOM.getBoxModel',
                 'Network.getResponseBody', 'Page.getLayoutMetrics', 'Page.captureScreenshot'}


class CdpCommandTimeout(TimeoutError):
    def __init__(self, method, timeout):
        super().__init__(f'CDP command timed out: {method} after {timeout:g}s')
        self.method = method
        self.timeout = timeout


class Session:
    def __init__(self, max_actions=40, min_action_interval=12):
        self.pending = {}; self.next_id = 0; self.sid = None
        self.requests = {}; self.events = []; self.stopped = ''; self.actions = 0
        self.last_action = 0; self.lock = asyncio.Lock(); self.url = ''
        self.search_focused = False
        self.done = asyncio.Event()
        self.max_actions = max_actions
        if not 8 <= min_action_interval <= 180:
            raise ValueError('Action interval must be between 8 and 180 seconds')
        self.min_action_interval = min_action_interval

    async def send(self, method, params=None, browser=False):
        if method not in ALLOWED: raise ValueError('Command is not allowed')
        self.next_id += 1
        future = asyncio.get_running_loop().create_future()
        self.pending[self.next_id] = future
        msg = {'id': self.next_id, 'method': method, 'params': params or {}}
        if not browser: msg['sessionId'] = self.sid
        timeout = 20 if method in READ_COMMANDS else 8
        try:
            await self.ws.send(json.dumps(msg))
            return await asyncio.wait_for(future, timeout)
        except TimeoutError as error:
            self.diagnostic('command_timeout', method=method, timeout_seconds=timeout)
            # Input commands are never replayed: a missing acknowledgement does not
            # establish whether the browser already performed the click or scroll.
            raise CdpCommandTimeout(method, timeout) from error
        finally: self.pending.pop(msg['id'], None)

    def diagnostic(self, event, **details):
        # No command parameters, page HTML, cookies or security IDs in diagnostics.
        entry = {'at': time.time(), 'event': event, **details}
        with (OUT / 'cdp-diagnostics.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + '\n')

    def fail_pending(self, reason):
        for future in list(self.pending.values()):
            if not future.done():
                future.set_exception(RuntimeError(reason))

    async def read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if msg.get('id') in self.pending:
                    future = self.pending[msg['id']]
                    if not future.done():
                        if 'error' in msg: future.set_exception(RuntimeError(msg['error']['message']))
                        else: future.set_result(msg.get('result', {}))
                    continue
                if msg.get('sessionId') != self.sid: continue
                method, p = msg.get('method'), msg.get('params', {})
                if method == 'Page.navigatedWithinDocument': self.url = p.get('url', self.url)
                if method in ('Inspector.detached', 'Inspector.targetCrashed'):
                    self.stopped = 'Browser target detached or crashed'
                if method == 'Page.frameNavigated' and not p.get('frame', {}).get('parentId'):
                    self.url = p['frame'].get('url', '')
                    if any(x in self.url for x in ['/web/user/', '/verify', '/security-check']):
                        self.stopped = 'Login or verification page reached'
                if method == 'Network.responseReceived':
                    response = p['response']; path = urlsplit(response['url']).path
                    if '/wapi/' in path and ('job/' in path or 'search/joblist' in path):
                        if response['status'] in (401, 403, 429): self.stopped = 'Job API rejected access'
                        self.requests[p['requestId']] = path
                if method == 'Network.loadingFinished' and p.get('requestId') in self.requests:
                    asyncio.create_task(self.body(p['requestId']))
            self.stopped = 'CDP connection closed'
            self.diagnostic('connection_closed')
            self.fail_pending(self.stopped)
        except Exception as error:
            self.stopped = 'Connection closed: ' + type(error).__name__
            self.diagnostic('reader_failed', error_type=type(error).__name__)
            self.fail_pending(self.stopped)

    async def body(self, request_id):
        path = self.requests.pop(request_id)
        try:
            response = await self.send('Network.getResponseBody', {'requestId': request_id})
            body = response.get('body', '')
            if response.get('base64Encoded'): body = base64.b64decode(body).decode('utf-8')
            data = json.loads(body)
            if data.get('code') not in (None, 0, '0'): self.stopped = 'Job API returned non-success code'
            # Keep only job/search responses, never cookies, headers, chat or resume data.
            entry = {'at': time.time(), 'path': path, 'data': data}
            entry = sanitize(entry)
            if entry is None: return
            self.events.append(entry)
            with (OUT / 'job-responses.jsonl').open('a', encoding='utf-8') as file:
                file.write(json.dumps(entry, ensure_ascii=False) + '\n')
        except Exception as error:
            self.events.append({'path': path, 'error': type(error).__name__})

    async def document(self):
        root = (await self.send('DOM.getDocument', {'depth': 1}))['root']['nodeId']
        html = (await self.send('DOM.getOuterHTML', {'nodeId': root}))['outerHTML']
        soup = BeautifulSoup(html, 'html.parser')
        for tag in soup(['script', 'style', 'noscript']): tag.decompose()
        text = soup.get_text(' ', strip=True)
        if any(x in text for x in ['您的访问行为异常', '访问过于频繁', '请完成安全验证', '账号存在异常']):
            self.stopped = 'Risk notice detected in page text'
        return root, html, soup, text

    async def operate(self, command):
        async with self.lock:
            op = command.get('op', 'snapshot')
            if op == 'finish':
                self.done.set()
                return {'finished': True, 'actions': self.actions, 'stopped': self.stopped}
            root, html, soup, text = await self.document()
            if op == 'describe':
                selector = command['selector']
                ids = (await self.send('DOM.querySelectorAll', {'nodeId': root, 'selector': selector}))['nodeIds']
                items = []
                for node in ids[:20]:
                    try: box = (await self.send('DOM.getBoxModel', {'nodeId': node}))['model']['content']
                    except RuntimeError: box = None
                    outer = (await self.send('DOM.getOuterHTML', {'nodeId': node}))['outerHTML']
                    items.append({'box': box, 'html': outer[:1800]})
                return {'items': items, 'stopped': self.stopped}
            if op == 'snapshot':
                (OUT / 'current.html').write_text(html, encoding='utf-8')
                return {'url': self.url, 'stopped': self.stopped, 'text': text[:22000],
                        'inputs': [dict(x.attrs) for x in soup.select('input')],
                        'links': [{'text': x.get_text(' ', strip=True)[:100], 'href': x.get('href'),
                                   'class': x.get('class')} for x in soup.select('a')][:100],
                        'events': len(self.events), 'actions': self.actions}
            if op == 'events': return {'events': self.events, 'stopped': self.stopped}
            if op == 'screenshot':
                params = {'format': 'png', 'captureBeyondViewport': False}
                if command.get('clip'): params['clip'] = command['clip']
                image = await self.send('Page.captureScreenshot', params)
                name = Path(command.get('name', 'evidence.png')).name
                (OUT / name).write_bytes(base64.b64decode(image['data']))
                return {'file': str(OUT / name)}
            if self.stopped: raise RuntimeError(self.stopped)
            if self.actions >= self.max_actions: raise RuntimeError('Session action limit reached')
            if time.monotonic() - self.last_action < self.min_action_interval:
                raise RuntimeError(f'Minimum {self.min_action_interval:g}-second action interval')
            if op in ('click', 'hover'):
                selector = command['selector']
                import re
                policy = OUT / 'allowed-selectors.json'
                extra = json.loads(policy.read_text(encoding='utf-8')) if policy.exists() else []
                card_selector = bool(re.fullmatch(r'\.card-area:nth-of-type\(\d{1,3}\) \.job-info', selector)
                    or re.fullmatch(r'\.card-area:has\(a\.job-name\[href="/job_detail/[A-Za-z0-9_~-]+\.html"\]\) \.job-info', selector))
                if selector not in (*extra, 'input.ipt-search[name=query]', 'input.input', 'button.btn-search', 'a.search-btn') and not card_selector:
                    raise ValueError('Only the search input/button and job cards are clickable')
                ids = (await self.send('DOM.querySelectorAll', {'nodeId': root, 'selector': selector}))['nodeIds']
                if len(ids) != 1: raise RuntimeError(f'Selector must identify one element; got {len(ids)}')
                selected = soup.select(selector)
                label = selected[0].get_text(' ', strip=True) if selected else ''
                # A job title/tag may contain words such as 沟通. Only the verified
                # job-info container is exempt; actual account/action controls stay blocked.
                card_region = bool(selected and selected[0].name == 'div'
                    and 'job-info' in selected[0].get('class', [])
                    and card_selector
                    and selected[0].select_one('a.job-name[href^="/job_detail/"]')
                    and not selected[0].select_one('button, .op-btn, input'))
                if not card_region and any(x in label for x in ['沟通', '投递', '收藏', '打招呼', '退出', '切换身份']):
                    raise RuntimeError('Account/business action is prohibited')
                self.search_focused = bool(selected and selected[0].name == 'input' and selected[0].get('type', 'text') == 'text')
                quad = (await self.send('DOM.getBoxModel', {'nodeId': ids[0]}))['model']['content']
                x, y = sum(quad[::2])/4, sum(quad[1::2])/4
                metrics = await self.send('Page.getLayoutMetrics')
                viewport = metrics.get('cssVisualViewport', metrics.get('visualViewport', {}))
                if not (0 < x < viewport['clientWidth'] and 0 < y < viewport['clientHeight']):
                    raise RuntimeError('Element is outside viewport; scroll normally before clicking')
                for kind in (['mouseMoved'] if op == 'hover' else ['mouseMoved', 'mousePressed', 'mouseReleased']):
                    await self.send('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y,
                                   'button': 'left', 'clickCount': 1})
            elif op == 'text':
                if command['text'] not in ['半糖', '半糖去冰', '环平', '元保', '保险投放', '清韬科技',
                        '信息流优化师', '保险运营', '保险信息流', '信息流投放', '保险优化师']:
                    raise ValueError('Search term outside approved scope')
                if not self.search_focused: raise ValueError('Focus the verified search input first')
                for kind in ['keyDown', 'keyUp']:
                    await self.send('Input.dispatchKeyEvent', {'type': kind, 'key': 'a', 'code': 'KeyA',
                        'windowsVirtualKeyCode': 65, 'modifiers': 2})
                await self.send('Input.insertText', {'text': command['text']})
            elif op == 'key':
                if command['key'] not in ('Enter', 'Escape', 'Backspace'): raise ValueError('Key not allowed')
                for kind in ['keyDown', 'keyUp']:
                    await self.send('Input.dispatchKeyEvent', {'type': kind, 'key': command['key'],
                        'windowsVirtualKeyCode': {'Enter': 13, 'Escape': 27, 'Backspace': 8}[command['key']]})
            elif op == 'scroll':
                x, y = command.get('x', 900), command.get('y', 600)
                await self.send('Input.dispatchMouseEvent', {'type': 'mouseWheel', 'x': x, 'y': y,
                    'deltaX': 0, 'deltaY': max(-600, min(600, command.get('delta', 500)))})
            else: raise ValueError('Unknown operation')
            self.actions += 1; self.last_action = time.monotonic()
            return {'ok': True, 'actions': self.actions}


async def main():
    if (ROOT / 'jd-review.lock').exists():
        raise RuntimeError('A bounded JD review is running; do not attach a second controller')
    with httpx.Client(trust_env=False, timeout=5) as client:
        endpoint = client.get('http://127.0.0.1:9223/json/version').json()['webSocketDebuggerUrl']
        targets = client.get('http://127.0.0.1:9223/json/list').json()
    pages = [x for x in targets if x['type'] == 'page' and urlsplit(x['url']).hostname == 'www.zhipin.com']
    if len(pages) != 1: raise RuntimeError('Exactly one BOSS page is required')
    session = Session(); session.url = pages[0]['url']; loop = asyncio.get_running_loop()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            if self.headers.get('Authorization') != 'Bearer ' + SECRET or self.headers.get('Origin'):
                self.send_error(403); return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4096: raise ValueError('Bad request size')
                value = json.loads(self.rfile.read(length))
                result = asyncio.run_coroutine_threadsafe(session.operate(value), loop).result(35)
                body = json.dumps(result, ensure_ascii=False).encode()
                self.send_response(200); self.end_headers(); self.wfile.write(body)
            except Exception as error:
                self.send_response(409); self.end_headers(); self.wfile.write(str(error).encode('utf-8'))
    async with websockets.connect(endpoint, ping_interval=None, max_size=16*1024*1024) as session.ws:
        reader = asyncio.create_task(session.read())
        session.sid = (await session.send('Target.attachToTarget', {'targetId': pages[0]['id'], 'flatten': True}, True))['sessionId']
        await session.send('Network.enable'); await session.send('Page.enable')
        server = HTTPServer(('127.0.0.1', 0), Handler)
        (ROOT / 'control.json').write_text(json.dumps({'port': server.server_port, 'token': SECRET, 'output': str(OUT),
            'browser_pid': int(os.environ['OFFER_JD_BROWSER_PID']) if os.environ.get('OFFER_JD_BROWSER_PID') else None}), encoding='utf-8')
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print('Local JD session ready', flush=True)
        try:
            try: await asyncio.wait_for(session.done.wait(), 1200)
            except asyncio.TimeoutError: pass
        finally:
            await asyncio.to_thread(server.shutdown)
            server.server_close(); reader.cancel()
            (ROOT / 'control.json').unlink(missing_ok=True)

if __name__ == '__main__': asyncio.run(main())
