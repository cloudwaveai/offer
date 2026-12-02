"""鉴权工具:密码哈希 + 签名 token。

- 密码:Argon2id(抗 GPU 暴破,业界密码存储金标准),存 argon2 自带的 $argon2id$... 串。
  兼容历史 sha256 的 "salt$hexdigest" 格式:校验通过后由上层触发重哈希升级。
- token:自签名格式 "payload.signature"。payload 是 base64(username|expire_ts),
  signature 是 hmac-sha256(payload, secret)。无状态,不需存库。
"""
import base64
import hashlib
import hmac
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError

from .config import settings


# Argon2id 哈希器(参数用库默认,已是 OWASP 推荐档位)
_ph = PasswordHasher()


# —— 密码哈希 ——

def hash_password(password: str) -> str:
    """生成 Argon2id 密码哈希(自带盐和参数,存储串以 $argon2id$ 开头)。"""
    return _ph.hash(password)


def _verify_legacy_sha256(password: str, stored: str) -> bool:
    """校验历史 sha256 格式 "salt$hexdigest"。仅用于平滑迁移老密码。"""
    try:
        salt, h = stored.split("$", 1)
    except ValueError:
        return False
    calc = hashlib.sha256((salt + password).encode()).hexdigest()
    return hmac.compare_digest(calc, h)


def verify_password(password: str, stored: str) -> bool:
    """校验明文密码与存储哈希是否匹配(兼容 Argon2id 和历史 sha256)。"""
    if stored and stored.startswith("$argon2"):
        try:
            return _ph.verify(stored, password)
        except (VerifyMismatchError, InvalidHashError):
            return False
    # 历史 sha256 格式
    return _verify_legacy_sha256(password, stored)


def needs_rehash(stored: str) -> bool:
    """判断存储的哈希是否需要升级重算(老 sha256 格式,或 argon2 参数已过时)。"""
    if not stored or not stored.startswith("$argon2"):
        return True   # 历史 sha256,需升级到 argon2
    try:
        return _ph.check_needs_rehash(stored)
    except InvalidHashError:
        return True


# —— token 签名/校验 ——

def _sign(payload_b64: str) -> str:
    sig = hmac.new(settings.secret_key.encode(), payload_b64.encode(), hashlib.sha256)
    return base64.urlsafe_b64encode(sig.digest()).decode().rstrip("=")


def create_token(username: str) -> str:
    """生成带过期时间的签名 token"""
    expire = int(time.time()) + settings.token_expire_hours * 3600
    raw = f"{username}|{expire}"
    payload_b64 = base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")
    return f"{payload_b64}.{_sign(payload_b64)}"


def verify_token(token: str) -> str | None:
    """校验 token,返回用户名;无效或过期返回 None"""
    try:
        payload_b64, sig = token.split(".", 1)
    except (ValueError, AttributeError):
        return None
    # 验签(防伪造)
    if not hmac.compare_digest(sig, _sign(payload_b64)):
        return None
    try:
        pad = "=" * (-len(payload_b64) % 4)
        raw = base64.urlsafe_b64decode(payload_b64 + pad).decode()
        username, expire = raw.split("|", 1)
    except Exception:
        return None
    if int(expire) < int(time.time()):
        return None  # 已过期
    return username
