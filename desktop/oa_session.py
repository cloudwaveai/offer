"""Retain a verified OA session across random loopback-port restarts."""
from . import state
import hmac
from threading import RLock

_session_lock = RLock()


class OASession:
    def __init__(self,path):self.path=path

    def load(self):
        with _session_lock: return self._load()

    def _load(self):
        from app.crypto import decrypt,is_encrypted
        from cryptography.exceptions import InvalidTag
        try:
            value=state.read_json(self.path).get('token','')
            return decrypt(value) if is_encrypted(value) else ''
        except (ValueError,TypeError,KeyError,InvalidTag):return ''

    def save(self,token):
        from app.crypto import encrypt
        with _session_lock: state.write_json(self.path,{'token':encrypt(token)})

    def clear(self):
        with _session_lock: self.path.unlink(missing_ok=True)

    def invalidate(self,token):
        with _session_lock:
            saved=self.load()
            if not token or not saved or not hmac.compare_digest(token.encode('utf-8'),saved.encode('utf-8')): return False
            self.clear()
            return True
