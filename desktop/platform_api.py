"""Local platform session metadata, independent of collector node presence."""
from fastapi import APIRouter, Depends, HTTPException
from datetime import datetime

LABELS = {'boss': 'BOSS直聘', 'douyin': '抖音', 'weibo': '微博', 'toutiao': '今日头条', 'baidu': '百度搜索'}
STATES = {'unknown', 'saved', 'logged_in', 'logged_out', 'verification'}


def timestamp(value):
    try:
        if not isinstance(value, str) or len(value) > 40: return ''
        datetime.fromisoformat(value.replace('Z', '+00:00'))
        return value
    except ValueError:
        return ''


def status_reader(dispatch):
    def read(refresh=False):
        try:
            snapshot = dispatch('platform-status', {'refresh': refresh})
            rows = snapshot['items']
            if not isinstance(rows, list) or len(rows) != len(LABELS): raise ValueError('invalid platform list')
            by_key = {item['platform']: item for item in rows}
            if set(by_key) != set(LABELS): raise ValueError('invalid platform keys')
            items = []
            for key, label in LABELS.items():
                item = by_key[key]; login = item.get('login') or {}
                items.append({'platform': key, 'label': label, 'available': item.get('available') is True,
                    'blocked': bool(item.get('blocked')), 'requires_login': key != 'baidu',
                    'login': {'state': login.get('state') if login.get('state') in STATES else 'unknown',
                              **{field: timestamp(login.get(field)) for field in ('checked_at', 'last_confirmed_at', 'expires_at')}}})
            return {'items': items, 'storage_error': bool(snapshot.get('storage_error'))}
        except Exception as error:
            raise HTTPException(503, '本地平台状态暂不可用，请重试') from error
    return read


def create_router(current_user, read):
    router = APIRouter(prefix='/api/desktop/platforms', dependencies=[Depends(current_user)])
    @router.get('')
    def status():
        return read()
    @router.post('/check')
    def check():
        return read(refresh=True)
    return router
