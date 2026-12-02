"""Desktop-only identity, issued through the host's single-use bootstrap."""
import hmac
import secrets
import threading

from fastapi import HTTPException


class LocalIdentity:
    def __init__(self):
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.revoked = False

    def status(self):
        return {'mode': 'local', 'feishu_ready': False}

    def member(self, token):
        with self.lock:
            if (self.revoked or not isinstance(token, str) or
                    not hmac.compare_digest(token.encode('utf-8'), self.token.encode('ascii'))):
                raise HTTPException(401, '本机会话无效，请重新启动软件')
            return {'id': 'local-owner', 'display_name': '本机用户',
                    'avatar': '', 'role': 'admin'}

    def logout(self, token):
        with self.lock:
            self.member(token)
            self.revoked = True

    def start(self):
        raise HTTPException(403, '本机模式无需飞书登录，请重新启动软件')

    def poll(self, state):
        raise HTTPException(403, '本机模式不接受外部登录会话')

    def cancel(self, state):
        return None
