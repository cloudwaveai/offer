"""原始 CDP over WebSocket 客户端。

【为什么不用 Playwright】(见项目记忆 cdp-fixed-port)
Playwright 的 connect_over_cdp 断开时会关闭浏览器,导致 9222 反复被杀。
这里用原始 websocket 直连 Chrome DevTools Protocol:客户端断开【不会】
关浏览器,可证明安全。probe.py 已验证此方案。

用途:连接已在 9222 运行的 Chrome,被动订阅 Network 事件,拦截指定接口
的响应体。绝不发送导航/关闭指令(克制原则)。
"""
import asyncio
import json
from typing import Callable, Optional
from urllib.parse import urlsplit

import httpx
import websockets

from .config import settings


def is_zhipin_page(url: str) -> bool:
    """按真实主机名识别页面，避免域名只出现在路径或查询参数中。"""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return parsed.scheme == "https" and (host == "zhipin.com" or host.endswith(".zhipin.com"))
    except ValueError:
        return False


def is_search_page(url: str) -> bool:
    """仅选择配置的招聘搜索页，不操作任意公司页或聊天页。"""
    if not is_zhipin_page(url):
        return False
    try:
        parsed = urlsplit(url)
        expected = urlsplit(settings.search_url)
        return (parsed.hostname == expected.hostname and parsed.port == expected.port and
                parsed.path.rstrip("/") == expected.path.rstrip("/"))
    except ValueError:
        return False


async def list_page_targets() -> list[dict]:
    """HTTP GET 拿所有 page 类型的 target(不影响浏览器)"""
    if settings.embedded_browser:
        from .electron_transport import browser_info
        target=await browser_info('recruit')
        return [target]
    r = httpx.get(f"{settings.cdp_endpoint}/json/list", timeout=5)
    targets = [t for t in r.json()
               if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    return targets


async def is_browser_alive() -> bool:
    """探测 9222 是否有活着的浏览器"""
    try:
        if settings.embedded_browser:
            from .electron_transport import browser_info
            await browser_info('recruit')
            return True
        httpx.get(f"{settings.cdp_endpoint}/json/version", timeout=5)
        return True
    except Exception:
        return False


async def _wait_result(ws, want_id: int, buffer: list) -> Optional[dict]:
    """等待带指定 id 的命令回包;中间遇到的事件消息暂存到 buffer 供上层处理"""
    for _ in range(80):
        raw = await ws.recv()
        data = json.loads(raw)
        if data.get("id") == want_id:
            return data.get("result")
        if data.get("method"):
            buffer.append(data)
    return None


async def listen_responses(
    ws_url: str,
    url_filter: Callable[[str], bool],
    on_body: Callable[[str, str], None],
    stop_event: asyncio.Event,
):
    """连一个 target,拦截 url_filter 命中的 JSON 响应,回调 on_body(url, body)。

    纯被动:只启用 Network、订阅事件、拉响应体。不发任何导航/关闭指令。
    stop_event 置位后优雅退出。断开不影响浏览器。
    """
    if settings.embedded_browser:
        from .safe_session import SafeSession
        async with SafeSession('native:recruit',url_filter,on_body) as session:
            while not stop_event.is_set():
                if session.target_gone: raise RuntimeError(session.target_gone_reason)
                try: await asyncio.wait_for(stop_event.wait(), timeout=.5)
                except asyncio.TimeoutError: pass
        return
    msg_id = 0
    req_url: dict[str, str] = {}
    pending: list = []  # 命令等待期间夹带的事件,回填处理

    async with websockets.connect(ws_url, max_size=None) as ws:
        msg_id += 1
        await ws.send(json.dumps({"id": msg_id, "method": "Network.enable"}))

        while not stop_event.is_set():
            # 优先消费等待命令时缓存的事件
            if pending:
                data = pending.pop(0)
            else:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                data = json.loads(raw)

            method = data.get("method")
            if method == "Network.responseReceived":
                p = data["params"]
                resp = p["response"]
                url = resp.get("url", "")
                if "json" in resp.get("mimeType", "") and url_filter(url):
                    req_url[p["requestId"]] = url

            elif method == "Network.loadingFinished":
                rid = data["params"]["requestId"]
                url = req_url.pop(rid, None)
                if not url:
                    continue
                msg_id += 1
                this_id = msg_id
                await ws.send(json.dumps({
                    "id": this_id,
                    "method": "Network.getResponseBody",
                    "params": {"requestId": rid},
                }))
                result = await _wait_result(ws, this_id, pending)
                if result and result.get("body"):
                    on_body(url, result["body"])
