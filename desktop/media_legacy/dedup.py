"""内容去重：基于 SimHash 的近似去重。

不依赖外部 simhash 库，内置轻量实现，避免装包失败阻塞雏形。
"""
import hashlib
import re
from collections import Counter


def _tokenize(text: str) -> list[str]:
    """简单分词：中文按 2-gram，英文/数字按词。"""
    text = re.sub(r"\s+", "", text)
    tokens: list[str] = []
    # 英文与数字串
    tokens += re.findall(r"[a-zA-Z0-9]+", text)
    # 中文 2-gram
    zh = re.findall(r"[一-鿿]", text)
    tokens += ["".join(zh[i:i + 2]) for i in range(len(zh) - 1)]
    return tokens or [text]


def simhash(text: str, bits: int = 64) -> int:
    """计算文本 SimHash 指纹。"""
    v = [0] * bits
    for token, weight in Counter(_tokenize(text)).items():
        h = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16)
        for i in range(bits):
            v[i] += weight if (h >> i) & 1 else -weight
    fingerprint = 0
    for i in range(bits):
        if v[i] > 0:
            fingerprint |= (1 << i)
    return fingerprint


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def fingerprint_hex(text: str) -> str:
    return format(simhash(text), "016x")


def is_duplicate(text: str, existing_fingerprints: list[str], threshold: int = 3) -> bool:
    """与已有指纹比较，汉明距离小于阈值即视为重复。"""
    return is_duplicate_fp(simhash(text), existing_fingerprints, threshold)


def is_duplicate_fp(fp: int, existing_fingerprints: list[str], threshold: int = 3) -> bool:
    """同 is_duplicate，但接收已算好的整型指纹，避免重复计算 simhash。"""
    for hexfp in existing_fingerprints:
        try:
            if hamming(fp, int(hexfp, 16)) <= threshold:
                return True
        except (ValueError, TypeError):
            continue
    return False
