"""独立企业数据解析器：不导入采集配置，不持有浏览器连接。"""
import json
import sys

MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
V8_TIMEOUT_MS = 3000
V8_MAX_MEMORY_BYTES = 64 * 1024 * 1024


def _parse(payload: bytes) -> dict:
    if not payload or len(payload) > MAX_INPUT_BYTES:
        raise ValueError("输入为空或超过 4 MiB")
    from py_mini_racer import MiniRacer

    expression = payload.decode("utf-8")
    context = MiniRacer()
    raw = context.eval(
        "JSON.stringify((" + expression + ").data[0])",
        timeout=V8_TIMEOUT_MS, max_memory=V8_MAX_MEMORY_BYTES,
    )
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_OUTPUT_BYTES - 128:
        raise ValueError("解析结果为空或超过 8 MiB")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("data[0] 必须是对象")
    return data


def worker_main() -> int:
    """管道只传 UTF-8 JSON；错误只返回类型，不返回输入内容。"""
    try:
        payload = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        result = {"ok": True, "data": _parse(payload)}
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MAX_OUTPUT_BYTES:
            raise ValueError("输出超过 8 MiB")
    except Exception as exc:
        encoded = json.dumps({"ok": False, "error": type(exc).__name__}).encode("utf-8")
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(worker_main())
