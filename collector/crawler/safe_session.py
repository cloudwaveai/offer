"""无 Runtime 的 CDP 会话:浏览器级连接 + 扁平 session 附加页面。

【为什么这么设计】(2026-07-17 单变量实测锁定的崩溃根因)
BOSS 反自动化指纹 = CDP 的 Runtime.enable / Runtime.evaluate 本身:一开 Runtime
并执行一次 evaluate,page target 约 336ms 就被销毁(调试 ws 随之断:no close frame
/ WinError 10061)。而 Network/Page/DOM/Input 域全部实测安全(存活 60~90s)。
所以本会话【永不开 Runtime、永不 evaluate、永不 JS .click()】,改用:
  · 读元素坐标  → DOM.getDocument(pierce) → performSearch → getBoxModel
  · 点击/输入/滚动 → Input 域(dispatchMouseEvent / insertText / mouseWheel)
  · 抓结果       → 被动 Network 事件 + getResponseBody

【浏览器级连接】连 /json/version 的浏览器级 ws,用 Target.attachToTarget(flatten)
附加到搜索页,拿到 sessionId,页面命令都带上它。好处:page target 万一还是被销毁,
targetDestroyed/targetCrashed 事件会通知我们,但【浏览器级主连接不断】,能干净收工
上报,而不是整条 ws 崩掉丢掉已采数据。

【克制】只点/输入传入的坐标与文字,绝不自己拼导航或搜索请求。断开不影响浏览器。
"""
import asyncio
import json
import random
import re

import httpx
import websockets

from .config import settings
from .cdp_policy import check_page_command
from .trace import tracer


async def browser_ws_url(endpoint: str | None = None) -> str:
    """从 /json/version 拿浏览器级 WebSocket 地址(不影响浏览器)。"""
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        r = await client.get(f"{endpoint or settings.cdp_endpoint}/json/version")
        r.raise_for_status()
    url = r.json().get("webSocketDebuggerUrl")
    if not url:
        raise RuntimeError("拿不到浏览器级 webSocketDebuggerUrl(/json/version)")
    return url


class SafeSession:
    """浏览器级连接 + 附加单个页面 target,无 Runtime。"""

    def __init__(self, target_id: str, url_filter, on_body, *, endpoint: str | None = None,
                 navigation_validator=None):
        self.target_id = target_id          # 要附加的搜索页 targetId
        self.url_filter = url_filter          # (url:str)->bool
        self.on_body = on_body                # (url:str, body:str)->None
        self._ws = None
        self._session_id = None               # attachToTarget 返回的扁平 session
        self._msg_id = 100
        self._req_url = {}                    # requestId -> url(命中过滤的响应)
        self._pending = {}                    # 命令 id -> Future
        self._reader = None
        self._closed = False
        # target 销毁/崩溃标志:置位后采集循环应立即收手(页面已不在,再操作无意义)
        self.target_gone = False
        self.target_gone_reason = ""
        self._doc_root = None                 # 最近一次 DOM.getDocument 的根 nodeId
        self.endpoint = endpoint
        self.navigation_validator = navigation_validator
        self._native = None
        self.max_message_size = None
        self._body_tasks = set()
        self._body_task_limit = 64

    async def __aenter__(self):
        try:
            return await self._open()
        except BaseException:
            await self.__aexit__(None,None,None)
            raise

    async def _open(self):
        if settings.embedded_browser or (self.endpoint or '').startswith('electron://'):
            from .electron_transport import ElectronConnection
            role=self.endpoint.removeprefix('electron://') if (self.endpoint or '').startswith('electron://') else 'recruit'
            if self.target_id!='native:'+role: raise RuntimeError('Electron 页面归属不一致')
            self._native=await ElectronConnection(role).__aenter__()
            self._ws=self._native;self._session_id=self._native.lease
            self._reader=asyncio.create_task(self._read_loop())
            for domain in ('Network.enable','DOM.enable','Page.enable'): await self._session_cmd(domain)
            return self
        ws_url = await browser_ws_url(self.endpoint)
        # ping_interval=None:关客户端心跳,交给读循环自然收发(页面繁忙时默认心跳会误断)
        self._ws = await websockets.connect(ws_url, max_size=self.max_message_size,
                                            ping_interval=None,
                                            open_timeout=8, close_timeout=2)
        self._reader = asyncio.create_task(self._read_loop())
        # 订阅 target 生命周期事件(浏览器级),这样 target 消失能收到通知
        await self._command("Target.setDiscoverTargets", {"discover": True})
        # 扁平附加到搜索页:flatten=True 让页面事件直接带 sessionId 走主连接
        res = await self._command("Target.attachToTarget",
                                   {"targetId": self.target_id, "flatten": True})
        self._session_id = (res or {}).get("sessionId")
        if not self._session_id:
            raise RuntimeError("attachToTarget 未返回 sessionId,无法附加页面")
        tracer.act(f"SafeSession 附加成功 target={self.target_id[-12:]} "
                   f"session={self._session_id[-8:]}")
        # 页面域:只开 Network(抓结果)+ DOM(读坐标)+ Page(观测导航),【绝不开 Runtime】
        await self._session_cmd("Network.enable")
        await self._session_cmd("DOM.enable")
        await self._session_cmd("Page.enable")
        tracer.act("页面域已启用 Network+DOM+Page(无 Runtime)")
        return self

    async def __aexit__(self, *exc):
        self._closed = True
        tasks = list(self._body_tasks)
        if self._reader: tasks.append(self._reader)
        for task in tasks: task.cancel()
        for future in self._pending.values():
            if not future.done(): future.cancel()
        self._pending.clear()
        self._req_url.clear()
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
        if tasks: await asyncio.gather(*tasks, return_exceptions=True)
        self._body_tasks.clear()

    # —— 命令收发:浏览器级(_command)与页面级(_session_cmd) ——

    async def _command(self, method, params=None, timeout=10.0):
        """发一条【浏览器级】命令并等回包。"""
        return await self._send(method, params, timeout, session_id=None)

    async def _session_cmd(self, method, params=None, timeout=10.0):
        """发一条【页面级】命令(自动带 sessionId)并等回包。"""
        return await self._send(method, params, timeout,
                                session_id=self._session_id)

    async def _send(self, method, params, timeout, session_id):
        if session_id is not None:
            allow_navigation = method == 'Page.navigate' and self.navigation_validator is not None
            check_page_command(method, allow_navigation=allow_navigation)
            if allow_navigation and not self.navigation_validator((params or {}).get('url', '')):
                raise ValueError('Navigation outside the selected platform is prohibited')
        elif method not in ("Target.setDiscoverTargets", "Target.attachToTarget"):
            raise ValueError(f"采集器不支持浏览器命令: {method}")
        elif method == "Target.attachToTarget" and (params or {}).get("targetId") != self.target_id:
            raise ValueError("只能附加本任务选定的搜索页")
        if self._native is not None:
            return await self._native.command(method,params,timeout)
        self._msg_id += 1
        mid = self._msg_id
        fut = asyncio.get_event_loop().create_future()
        self._pending[mid] = fut
        msg = {"id": mid, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        try:
            await self._ws.send(json.dumps(msg))
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            self._pending.pop(mid, None)
            if not fut.done(): fut.cancel()

    def _fail_pending(self, exc: Exception):
        """读循环终止时唤醒所有等待命令,让调用方拿到真实错误而非连续超时。"""
        pending = list(self._pending.values())
        self._pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(exc)

    def set_capture(self, url_filter, on_body):
        """中途切换抓取目标(翻页听 geeks.json → 详情听 geek/info)。读循环实时读。"""
        self.url_filter = url_filter
        self.on_body = on_body

    async def _read_loop(self):
        """持续读:命令回包唤醒 Future;Network 事件抓响应体;target 消失置标志。"""
        try:
            while not self._closed:
                raw = await self._ws.recv()
                data = json.loads(raw)
                mid = data.get("id")
                if mid is not None and mid in self._pending:
                    fut = self._pending.pop(mid)
                    if not fut.done():
                        # 命令出错(如页面已销毁)时 result 缺失、error 存在,回包也要唤醒
                        if data.get("error"):
                            fut.set_result({"__error__": data["error"]})
                        else:
                            fut.set_result(data.get("result"))
                    continue
                self._dispatch_event(data)
        except asyncio.CancelledError:
            pass
        except websockets.ConnectionClosed as e:
            if not self._closed:
                self.target_gone = True
                self.target_gone_reason = 'CDP 连接已关闭'
                tracer.act(f"SafeSession 读循环连接关闭:{e}")
                self._fail_pending(RuntimeError(f"CDP 连接已关闭:{e}"))
        except Exception as e:
            self.target_gone = True
            self.target_gone_reason = 'CDP 读循环异常'
            tracer.act(f"SafeSession 读循环异常:{type(e).__name__}:{e}")
            self._fail_pending(RuntimeError(f"CDP 读循环异常:{e}"))

    def _dispatch_event(self, data: dict):
        """分发事件。Network 抓响应体;Target 生命周期置 target_gone;Page 记导航。"""
        method = data.get("method")
        if not method or self._closed:
            return
        # —— target 生命周期(浏览器级):我们附加的页面被销毁/崩溃就置标志 ——
        if method in ("Target.targetDestroyed", "Target.targetCrashed"):
            p = data.get("params", {})
            tid = p.get("targetId", "")
            if tid == self.target_id:
                self.target_gone = True
                self.target_gone_reason = (
                    f"页面 target 已{'崩溃' if 'Crashed' in method else '销毁'}"
                    f"(targetId={tid[-12:]}),主连接仍在,收工上报")
                tracer.act(f"⚠ {self.target_gone_reason}")
            return
        if method == "Target.detachedFromTarget":
            p = data.get("params", {})
            if p.get("sessionId") == self._session_id:
                self.target_gone = True
                self.target_gone_reason = "页面 session 已 detach,收工上报"
                tracer.act(f"⚠ {self.target_gone_reason}")
            return
        # —— 页面级事件(带 sessionId)——
        if method == "Network.responseReceived":
            p = data["params"]
            resp = p["response"]
            url = resp.get("url", "")
            if "json" in resp.get("mimeType", "") and self.url_filter(url):
                if len(self._req_url)>=256:
                    self.target_gone=True;self.target_gone_reason='响应等待队列超出上限，已停止'
                    return
                self._req_url[p["requestId"]] = url
                tracer.net(f"命中响应头 {url[-60:]}")
        elif method == "Network.loadingFinished":
            rid = data["params"]["requestId"]
            url = self._req_url.pop(rid, None)
            if url:
                tracer.net(f"响应体加载完成,准备取 body {url[-50:]}")
                if len(self._body_tasks)>=self._body_task_limit:
                    self.target_gone=True;self.target_gone_reason='响应读取队列超出上限，已停止'
                    return
                task=asyncio.create_task(self._fetch_body(rid, url))
                self._body_tasks.add(task)
                task.add_done_callback(self._body_tasks.discard)
        elif method == 'Network.loadingFailed':
            self._req_url.pop(data['params']['requestId'], None)
        elif method == "Page.frameNavigated":
            fr = data.get("params", {}).get("frame", {})
            is_main = not fr.get("parentId")
            if is_main:
                tracer.page(f"★主页面导航 url={str(fr.get('url'))[-60:]}")

    async def _fetch_body(self, request_id, url):
        try:
            result = await self._session_cmd("Network.getResponseBody",
                                             {"requestId": request_id})
            if result and result.get("body"):
                tracer.net(f"✓ 取到响应体 {len(result['body'])} 字节 {url[-50:]}")
                self.on_body(url, result["body"])
            else:
                tracer.net(f"✗ 取响应体为空/失败 {url[-50:]}")
        except Exception as e:
            tracer.net(f"✗ 取响应体异常({e}) {url[-50:]}")

    # —— DOM 定位:读元素坐标,替代 evaluate(全程无 Runtime)——

    async def _refresh_doc(self) -> bool:
        """刷新 DOM 文档树(pierce=True 穿透 iframe)。performSearch 前必须先取一次。

        pierce=True 让 getDocument 把同源 iframe 的 contentDocument 也一并纳入,
        这样后面 performSearch 能搜到筛选/结果 iframe 里的元素(BOSS 搜索框、筛选项、
        候选人卡片都在同源子 iframe 内)。返回是否成功。
        """
        res = await self._session_cmd("DOM.getDocument",
                                      {"depth": -1, "pierce": True}, timeout=8.0)
        if not res or res.get("__error__") or "root" not in res:
            return False
        self._doc_root = res["root"]["nodeId"]
        return True

    async def _search_nodes(self, selector: str) -> list[int]:
        """按 CSS selector 搜出所有命中 nodeId(先刷新 pierce 文档树)。用完即弃搜索。"""
        if not await self._refresh_doc():
            return []
        res = await self._session_cmd("DOM.performSearch",
                                      {"query": selector,
                                       "includeUserAgentShadowDOM": True}, timeout=8.0)
        if not res or res.get("__error__"):
            return []
        search_id = res.get("searchId")
        count = res.get("resultCount", 0)
        if not search_id:
            return []
        try:
            if count <= 0: return []
            got = await self._session_cmd("DOM.getSearchResults",
                                          {"searchId": search_id,
                                           "fromIndex": 0, "toIndex": count}, timeout=8.0)
            if not got or got.get("__error__"):
                return []
            return got.get("nodeIds", [])
        finally:
            await self._session_cmd("DOM.discardSearchResults",
                                    {"searchId": search_id}, timeout=4.0)

    async def _node_html(self, node_id: int) -> str:
        """取节点 outerHTML 原文(含标签/属性)。DOM 域,不注入 JS。
        枚举卡片时用它:既能剥出文字指纹,又能正则抽 geek_id(data-geek-id/href),
        一次调用两用,不额外多发 DOM 命令。"""
        html = await self._session_cmd("DOM.getOuterHTML", {"nodeId": node_id}, timeout=6.0)
        return (html or {}).get("outerHTML", "") if html else ""

    @staticmethod
    def _html_to_text(outer: str) -> str:
        """outerHTML 原文 → 纯文本(去标签、压空白)。"""
        if not outer:
            return ""
        text = re.sub(r"<[^>]+>", "", outer)          # 去标签
        text = re.sub(r"&nbsp;?", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    async def _node_text(self, node_id: int) -> str:
        """取节点纯文本(去标签、压空白)。靠 getOuterHTML 剥标签,不注入 JS。"""
        return self._html_to_text(await self._node_html(node_id))

    async def find_center(self, selector: str, contains_text: str = "",
                          exact_text: str = "") -> dict | None:
        """按 CSS selector(可选再按文字过滤)定位元素,返回其中心在【顶层视口】的
        坐标 {x, y}。找不到返回 None。全程只用 DOM 域,不 evaluate。

        contains_text:文字【包含】命中即可(如"确定"按钮、"不限职位"下拉项)。
        exact_text :文字必须【完全相等】(筛选选项必须精确,否则"26年毕业"会误命中
                     "26年后毕业"、"男"会误命中含"男"的其它文案)。两者只用其一。
        坐标用 DOM.getBoxModel —— 返回的 quad 已是相对顶层页面视口的坐标,跨 iframe
        自动换算好。命中多个时取第一个能取到有效尺寸的(收起/隐藏元素尺寸为 0 跳过)。
        """
        node_ids = await self._search_nodes(selector)
        for nid in node_ids:
            if exact_text or contains_text:
                txt = await self._node_text(nid)
                if exact_text and txt != exact_text:
                    continue
                if contains_text and contains_text not in txt:
                    continue
            center = await self._box_center(nid)
            if center:
                return center
        return None

    async def exists(self, selector: str) -> bool:
        """selector 是否命中任意元素(用于判断详情面板是否已打开等)。"""
        return bool(await self._search_nodes(selector))

    async def _box_center(self, node_id: int) -> dict | None:
        """对某个 nodeId 取 BoxModel,算中心点(顶层视口坐标)。收起/不可见元素
        尺寸为 0 或取不到,返回 None。"""
        box = await self._session_cmd("DOM.getBoxModel", {"nodeId": node_id}, timeout=6.0)
        if not box or box.get("__error__"):
            return None
        model = box.get("model") or {}
        content = model.get("content")  # [x1,y1, x2,y2, x3,y3, x4,y4] 四角
        if not content or len(content) < 8:
            return None
        xs = content[0::2]
        ys = content[1::2]
        w = max(xs) - min(xs)
        h = max(ys) - min(ys)
        if w <= 0 or h <= 0:
            return None  # 收起态尺寸为 0
        # 一并带回宽高,让上层点击时能在卡片框内做随机抖动(避免每次都砸同一像素点,
        # 那是机器指纹)。w/h 供上层算安全抖动半径用。
        return {"x": round(sum(xs) / 4), "y": round(sum(ys) / 4),
                "w": round(w), "h": round(h)}

    # —— Input 动作:真实鼠标/键盘/滚轮,不依赖 Runtime ——

    async def real_click(self, x: float, y: float, click_count: int = 1):
        """在顶层视口坐标 (x,y) 派发真实鼠标点击(isTrusted=true)。
        只发一次定位移动 + 按下 + 松开(不做多步移动洪流,那是机器指纹)。"""
        base = {"button": "left", "clickCount": click_count}
        await self._session_cmd("Input.dispatchMouseEvent",
                                {"type": "mouseMoved", "x": x, "y": y}, timeout=6.0)
        await asyncio.sleep(random.uniform(0.15, 0.4))
        await self._session_cmd("Input.dispatchMouseEvent",
                                dict(base, type="mousePressed", x=x, y=y), timeout=6.0)
        await asyncio.sleep(random.uniform(0.06, 0.14))
        await self._session_cmd("Input.dispatchMouseEvent",
                                dict(base, type="mouseReleased", x=x, y=y), timeout=6.0)

    async def type_text(self, text: str):
        """真实键盘逐字输入到当前聚焦输入框(Input.insertText,isTrusted=true)。
        调用前需先 real_click 聚焦;覆盖旧词用三击选中(click_count=3)。"""
        for ch in text:
            await self._session_cmd("Input.insertText", {"text": ch}, timeout=6.0)
            await asyncio.sleep(random.uniform(0.15, 0.35))
            if random.random() < 0.15:
                await asyncio.sleep(random.uniform(0.3, 0.8))

    async def wheel_scroll(self, x: float, y: float, delta_y: float = 600):
        """在 (x,y) 处派发真实滚轮(Input.mouseWheel),向下滚 delta_y 像素。
        翻页/加载虚拟列表下一批用它 —— 不需要坐标计算、不需要 evaluate。
        delta_y 为负则向上滚(详情抓取前把列表从底部滚回顶部用)。"""
        await self._session_cmd("Input.dispatchMouseEvent",
                                {"type": "mouseWheel", "x": x, "y": y,
                                 "deltaX": 0, "deltaY": delta_y}, timeout=6.0)

    async def viewport_size(self) -> dict:
        """取顶层页面视口尺寸 {width, height}(Page 域,非 Runtime,安全)。
        用于判断卡片坐标是否落在可见区内——负 Y 或超出高度的卡片在屏幕外,点不到。
        取不到时给个保守默认(1536x730,常见笔记本视口)。"""
        m = await self._session_cmd("Page.getLayoutMetrics", {}, timeout=6.0)
        if m and not m.get("__error__"):
            # cssVisualViewport 优先(考虑缩放);退回 layoutViewport
            vv = m.get("cssVisualViewport") or m.get("layoutViewport") or {}
            w = vv.get("clientWidth") or vv.get("width")
            h = vv.get("clientHeight") or vv.get("height")
            if w and h:
                return {"width": round(w), "height": round(h)}
        return {"width": 1536, "height": 730}

    async def press_escape(self):
        """派发真实 ESC 键(Input.dispatchKeyEvent)。关详情面板的兜底手段。"""
        for typ in ("keyDown", "keyUp"):
            await self._session_cmd("Input.dispatchKeyEvent",
                                    {"type": typ, "key": "Escape",
                                     "code": "Escape", "windowsVirtualKeyCode": 27,
                                     "nativeVirtualKeyCode": 27}, timeout=6.0)
