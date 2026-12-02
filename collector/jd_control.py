"""向常驻本地 JD 会话发送一次受控动作；不直接访问招聘站点。"""
import argparse
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit, parse_qs

import httpx
from jd_evidence import read_jsonl

parser = argparse.ArgumentParser()
parser.add_argument('op', choices=['snapshot', 'describe', 'hover', 'click', 'text', 'key', 'scroll', 'events', 'screenshot', 'finish'])
parser.add_argument('--selector')
parser.add_argument('--text')
parser.add_argument('--key')
parser.add_argument('--name')
parser.add_argument('--delta', type=int)
parser.add_argument('--x', type=float)
parser.add_argument('--y', type=float)
parser.add_argument('--clip')
parser.add_argument('--brief', action='store_true')
args = vars(parser.parse_args())
brief = args.pop('brief')
if args['clip']: args['clip'] = json.loads(args['clip'])
command = {key: value for key, value in args.items() if value is not None}
root = Path(os.environ['LOCALAPPDATA']) / 'OfferJd'
config = json.loads((root / 'control.json').read_text(encoding='utf-8'))
output = Path(config['output'])
if config.get('browser_pid') and args['op'] in ('hover', 'click', 'text', 'key', 'scroll', 'screenshot'):
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    windows = []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect_window(handle, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(owner))
        if owner.value == config['browser_pid'] and user32.IsWindowVisible(handle): windows.append(handle)
        return True
    user32.EnumWindows(collect_window, 0)
    if not windows or any(user32.IsIconic(handle) for handle in windows):
        raise SystemExit('Browser is minimized/unavailable; no browser command sent.')
if command['op'] == 'click' and command.get('selector') in ('a.search-btn', 'button.btn-search'):
    log = output / 'actions.jsonl'
    history = list(read_jsonl(log)) if log.exists() else []
    searches = [event for event in history if event.get('status') == 200 and
                event['command'].get('selector') in ('a.search-btn', 'button.btn-search')]
    last_search = searches[-1]['at'] if searches else 0
    response_log = output / 'job-responses.jsonl'
    if response_log.exists():
        lists = [entry for entry in read_jsonl(response_log)
                 if entry.get('path') == '/wapi/zpgeek/search/joblist.json']
        if lists: last_search = max(last_search, lists[-1]['at'])
    if time.time() - last_search < 90:
        raise SystemExit('Search cooldown: wait at least 90 seconds between searches.')
response = httpx.post(f"http://127.0.0.1:{config['port']}",
    headers={'Authorization': 'Bearer ' + config['token']}, json=command, timeout=40, trust_env=False)
sys.stdout.reconfigure(encoding='utf-8')
with (output / 'actions.jsonl').open('a', encoding='utf-8') as file:
    file.write(json.dumps({'at': time.time(), 'command': command, 'status': response.status_code}, ensure_ascii=False) + '\n')
if response.status_code != 200:
    print(response.text); raise SystemExit(1)
data = response.json()
if args['op'] == 'snapshot':
    targets = httpx.get('http://127.0.0.1:9223/json/list', timeout=5, trust_env=False).json()
    pages = [x for x in targets if x['type'] == 'page' and urlsplit(x['url']).hostname == 'www.zhipin.com']
    if len(pages) == 1:
        data['url'] = pages[0]['url']
        with (output / 'observations.jsonl').open('a', encoding='utf-8') as file:
            file.write(json.dumps({'at': time.time(), 'url': data['url'],
                'query': parse_qs(urlsplit(data['url']).query), 'stopped': data.get('stopped')}, ensure_ascii=False) + '\n')
    if '/web/geek/resume' in data.get('url', ''):
        from bs4 import BeautifulSoup
        snapshot_path = output / 'current.html'
        soup = BeautifulSoup(snapshot_path.read_text(encoding='utf-8'), 'html.parser')
        purpose = soup.select_one('#purpose')
        dialogs = [node for node in soup.select('.dialog-wrap') if 'display: none' not in node.get('style', '')]
        fragment = '\n'.join(str(node) for node in ([purpose] if purpose else []) + dialogs)
        snapshot_path.write_text(fragment, encoding='utf-8')
        data['text'] = BeautifulSoup(fragment, 'html.parser').get_text(' ', strip=True)
        data['links'] = []
    (output / 'current.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    data['text'] = data.get('text', '')[-12000:]
    if brief:
        text = data['text']
        start = text.find('职位描述')
        data['text'] = text[start:text.find('求职工具', start)] if start >= 0 else (
            '没有找到相关职位' if '没有找到相关职位' in text else text[-3000:])
    data.pop('links', None)
    data['inputs'] = [x for x in data.get('inputs', []) if x.get('type') not in ('hidden', 'tel', 'password')]
print(json.dumps(data, ensure_ascii=False))
