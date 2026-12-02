"""将企业页数据打包函数交给受限子进程还原，不执行浏览器 Runtime。

子进程仅接收函数文本、返回 JSON；V8 的时间/内存限制与父进程的超时
共同限制解析。每次解析结束即退出，不共享浏览器连接或采集器配置。
这是故障与资源隔离，不是操作系统权限沙盒。
"""
import json
from pathlib import Path
import re
import subprocess
import sys

_ASSIGN_RE = re.compile(r"window\.__BOSSCOMPANY__\s*=\s*(.*?)</script>", re.S)
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
WORKER_TIMEOUT_SECONDS = 10
WORKER_FLAG = "--bosscompany-parser-worker"


def extract_bosscompany_iife(html: str) -> str | None:
    """从主文档 HTML 里抠出 __BOSSCOMPANY__ 的自执行函数体(去赋值左边、去尾分号)。

    返回可直接被 `(...)` 包起来求值的 IIFE 字符串;没抠到返回 None。
    """
    if not html:
        return None
    m = _ASSIGN_RE.search(html)
    if not m:
        return None
    body = m.group(1).strip()
    # 去掉尾部分号(打包尾常是 `...));` ),留下 `(function(...){...}(...))`
    body = body.rstrip().rstrip(";").strip()
    if not body.startswith("("):
        return None
    return body


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_FLAG]
    # 独立文件 + -I，不加载当前目录模块、用户 site 或 PYTHONPATH。
    return [sys.executable, "-I", str(Path(__file__).with_name("bosscompany_worker.py"))]


def eval_data0(iife: str) -> dict | None:
    """在临时子进程中取 data[0]；超时、崩溃、无效结果均返回 None。"""
    if not iife:
        return None
    payload = iife.encode("utf-8")
    if len(payload) > MAX_INPUT_BYTES:
        print("[还原] 数据打包函数超过 4 MiB，跳过本次解析。")
        return None
    worker = None
    try:
        worker = subprocess.Popen(
            _worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        output, _ = worker.communicate(payload, timeout=WORKER_TIMEOUT_SECONDS)
        if worker.returncode != 0 or len(output) > MAX_OUTPUT_BYTES:
            print("[还原] 解析子进程失败或结果过大，跳过本次解析。")
            return None
        result = json.loads(output)
        if not result.get("ok"):
            print(f"[还原] {str(result.get('error', '解析失败'))[:160]}")
            return None
        data = result.get("data")
        return data if isinstance(data, dict) else None
    except subprocess.TimeoutExpired:
        print("[还原] 解析子进程超时，已终止本次解析。")
        return None
    except (OSError, ValueError, AttributeError) as exc:
        print(f"[还原] 解析子进程异常:{type(exc).__name__}")
        return None
    finally:
        if worker is not None:
            if worker.poll() is None:
                worker.kill()
            # 回收进程并关闭管道，超时也不能遗留后台解析器。
            worker.communicate()


def data0_from_html(html: str) -> dict | None:
    """HTML → 提取数据函数 → 子进程还原 data[0]。失败返回 None。"""
    return eval_data0(extract_bosscompany_iife(html))
