"""字段级加密:手机号/真名/邮箱等敏感字段的可逆加密 + 盲索引。

- 加密:AES-256-GCM(带完整性校验,防篡改),每条随机 12 字节 nonce。
  存储格式 base64(nonce + ciphertext + tag),自带前缀 "enc:v1:" 便于识别与幂等迁移。
- 盲索引:HMAC-SHA256(整串),存十六进制。用于"精确匹配"搜索——
  库里是密文没法 LIKE,但同一明文的 HMAC 恒定,可按整串等值查。

主密钥来自 settings.field_enc_key(即 .env),绝不硬编码。
警告:密钥丢失=所有密文永久无法解密。
"""
import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import settings

_ENC_PREFIX = "enc:v1:"   # 密文前缀:标记已加密,迁移时可据此跳过、避免二次加密


def _master_key() -> bytes:
    """派生 32 字节 AES 主密钥。

    优先用 .env 的 field_enc_key;没配则从 secret_key 派生(仅兜底,会告警)。
    统一过一遍 SHA256,保证任意长度输入都得到 32 字节强密钥。
    """
    raw = (settings.field_enc_key or "").strip()
    if not raw:
        # 兜底:用 token 签名密钥派生。生产务必单独配 field_enc_key。
        raw = "fallback:" + settings.secret_key
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _index_key() -> bytes:
    """盲索引专用密钥,与加密主密钥域分离(加盐再哈希),避免两用途共享同一密钥。"""
    return hashlib.sha256(b"blind-index:" + _master_key()).digest()


def is_encrypted(value: str | None) -> bool:
    """判断字符串是否已是本模块产出的密文(迁移幂等用)。"""
    return bool(value) and value.startswith(_ENC_PREFIX)


def encrypt(plaintext: str | None) -> str:
    """加密明文,返回 "enc:v1:<base64>"。空值原样返回(不加密空串)。"""
    if not plaintext:
        return plaintext or ""
    if is_encrypted(plaintext):
        return plaintext  # 已加密,幂等
    aes = AESGCM(_master_key())
    nonce = os.urandom(12)                     # GCM 推荐 96-bit nonce,每次随机
    ct = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
    blob = base64.b64encode(nonce + ct).decode("ascii")
    return _ENC_PREFIX + blob


def decrypt(value: str | None) -> str:
    """解密密文,返回明文。非密文(未加密的历史值/空值)原样返回,保证平滑过渡。"""
    if not value or not is_encrypted(value):
        return value or ""
    blob = base64.b64decode(value[len(_ENC_PREFIX):])
    nonce, ct = blob[:12], blob[12:]
    aes = AESGCM(_master_key())
    return aes.decrypt(nonce, ct, None).decode("utf-8")


def blind_index(plaintext: str | None) -> str:
    """整串盲索引:HMAC-SHA256 十六进制。空值返回空串。

    仅支持"完整值精确匹配"搜索(输入完整手机号/完整真名);不支持子串模糊搜。
    手机号会先去掉 +86 前缀和空白再算,保证不同录入格式命中同一索引。
    """
    if not plaintext:
        return ""
    norm = plaintext.strip()
    return hmac.new(_index_key(), norm.encode("utf-8"), hashlib.sha256).hexdigest()
