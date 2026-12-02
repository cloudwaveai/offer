"""企业岗位监控采集:连 9223,开自己的新标签 fetch 品牌岗位接口,全量拉取后推送。

和候选人采集(collect.py)是两条独立线:
- 候选人:连 9222(招聘号),被动抓 geeks.json。
- 企业:连 9223(独立身份),主动 fetch brand/job/querylist.json 翻页拉全量。

【必须开新标签】(实测定案 2026-07-13,见记忆 company-collect-newtab):
在用户【活标签】上连续 fetch 会崩整个 Chrome(第2页就 no close frame)。
和招聘线一样的坑(见 pw-newpage-not-crash)。所以:
  Target.createTarget 开自己的新标签 -> Page.navigate 到公司主页(同源,
  fetch 才不跨域、带登录 cookie)-> 在新标签里翻页 fetch -> 收尾 closeTarget。
全程不碰用户活标签,崩了也只崩自己那个。

克制(见 crawl-restraint):每页之间随机停顿模拟真人,不高频;一天跑 1~2 次足够。

用法:
  python company_collect.py --brand-id "07197036decb83430XJ7296-EA~~"
  python company_collect.py --brand-id "xxx" --remote http://localhost:8000 --key <ingest_key>
"""
import argparse
import asyncio
import json
import random
import sys

import httpx
import websockets

from crawler.company_parser import (parse_jobs_from_data0, parse_jobs,
                                    POSITION_TYPES)
from crawler.bosscompany_eval import data0_from_html
from crawler.config import settings
from crawler.cdp import is_zhipin_page
from crawler.cdp_policy import check_page_command

# 内联 UTF-8(自包含,不依赖 backend)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

COMPANY_CDP_PORT = settings.company_cdp_port
CDP_ENDPOINT = settings.company_cdp_endpoint
_DEBUG = False   # --debug 打开:抓HTML/还原失败时打印诊断,排查用
_SKIP_JD = False # --no-jd 打开:跳过点卡片取JD,只验证读列表+点击翻页(验证分页用)

# 进度心跳钩子:agent 守护进程在跑任务前设成"更新 liveness 时间戳"的函数。采集层每有
# 一步真实进展(翻一页、点开一个岗位、白捡到JD)就调一次,让心跳线程据此判断"主循环
# 还在正常干活"而不停发心跳。全量取JD的单任务可能跑很久,靠这个避免被20分钟卡死闸门误伤。
# 默认空操作:CLI 单机跑(无 agent)时不需要,调用处 _progress() 统一兜 None。
_on_progress = None


def set_progress_hook(fn):
    """agent 守护进程注入进度回调(见模块级 _on_progress 说明)。传 None 清除。"""
    global _on_progress
    _on_progress = fn


def _progress():
    """打一次进度心跳(采集有实际进展时调)。钩子未设或抛错都吞掉,绝不影响采集本身。"""
    cb = _on_progress
    if cb is None:
        return
    try:
        cb()
    except Exception:
        pass


# 登录页特征串:未登录时 BOSS 把公司页/职位页重定向到登录页,主文档 HTML 变成登录页。
# 登录页里【绝不会有】__BOSSCOMPANY__ 数据(那只在真实公司页 SSR),且含这些登录特征。
# 用它区分"未登录"(可恢复,提示扫码) vs "brandId失效/风控"(数据异常,另行排查)。
_LOGIN_MARKERS = ("请登录", "扫码登录", "/web/user/?ka=header-login",
                  "login-register", "wx_scan", "safe/verify-slider")


def _looks_like_login(html: str) -> bool:
    """判断主文档 HTML 是不是登录页(未登录被重定向)。纯文本判据,零主动请求。

    判据:HTML 里【没有】__BOSSCOMPANY__ 数据包(真实公司页必有),【且】命中登录特征串。
    两个条件都要:光没有数据包可能是风控/brandId失效;再命中登录特征才坐实是"未登录"。"""
    if not html:
        return False   # 空 HTML 归为"页面没加载"(风控/超时),不武断判未登录
    if "__BOSSCOMPANY__" in html:
        return False   # 有数据包=真实公司页已出,肯定是登录态
    low = html.lower()
    return any(m.lower() in low for m in _LOGIN_MARKERS)
# 硬上限:按分类采后单个分类岗位数不多,10 页足够覆盖,远小于旧的 40 页。
# 收紧上限=收紧翻页失控的风险敞口(风控命门,页数越少越安全)。真到 10 页还没完,
# 也宁可截断——单分类正常不会有那么多在招岗位,到顶多半是异常/被塞了脏数据。
MAX_PAGES = 10

# —— 采集入口:被动抓主文档 HTML,本地还原 __BOSSCOMPANY__.data[0] ——
# 【关键定案 2026-07-20】企业招聘页把岗位数据打包成一段命令式自执行函数,内联在
# 主文档 HTML 里:window.__BOSSCOMPANY__=(function(...){...}(...))。它自包含、零浏览器
# API 依赖,但命令式赋值无法纯文本还原,必须执行 JS 才能取数据。
#
# 【无 Runtime 做法】(见记忆 runtime-enable-detected):浏览器侧【只被动抓主文档 HTML】
# (Network 域,和候选人 safe 线同款,零 Runtime、不点亮自动化指纹);把那段 IIFE 拿到
# 本地进程用 py_mini_racer 沙箱执行取 data[0](见 crawler/bosscompany_eval)。
# 数据地图:岗位/分类/分页都在 data[0].brandJobInfo 下(见 company_parser.parse_jobs_from_data0)。
# 分类切换=换 URL(/gongsi/job/{code}/{brand}.html),翻页=URL带page,全是页面原生导航。


async def _browser_ws() -> str | None:
    """拿 9223 的【浏览器级】ws 端点(用来 createTarget 开新标签)。"""
    try:
        r = httpx.get(f"{CDP_ENDPOINT}/json/version", timeout=5)
    except Exception as e:
        print(f"[错误] 连不上 CDP {CDP_ENDPOINT}: {e}")
        print("请先跑 start_company_browser.py 起 9223 浏览器并登录。")
        return None
    return r.json().get("webSocketDebuggerUrl")


class _Conn:
    """浏览器级 CDP 连接 + 新标签会话。命令都带 sessionId 发给新标签。

    读循环把回包按 id 唤醒对应 Future(和招聘线 session.py 一个套路)。
    """

    def __init__(self, ws):
        self.ws = ws
        self.session_id = ""
        self.target_id = ""
        self._hosted_tab = False
        self._mid = 0
        self._pending: dict = {}
        self._reader = None
        self._failure = ''
        self._body_tasks = set()
        # —— 被动抓主文档 HTML(无 Runtime 的数据来源)——
        # 每次导航后,记住这一轮主文档(Document)那条请求的 requestId,等它
        # loadingFinished 再 getResponseBody 拿 HTML。navigate 前调 _arm_html() 复位。
        self._main_req_id = ""       # 本轮主文档请求 id
        self._main_done = None       # asyncio.Event:本轮主文档响应体已就绪
        # —— 被动抓 detail.json(点岗位卡片触发的 JD 详情接口)——
        # 点击卡片后,页面 JS 会发 seo/job/detail.json;这里记 requestId,loadingFinished
        # 后取 body 解析,按 encryptId 存进 _jd_by_id 供上层轮询回填(全程被动,不拼请求)。
        self._detail_reqs = {}       # requestId -> True(命中的 detail 请求)
        self.jd_by_id = {}           # encryptId(=job_id) -> postDescription 正文
        self.detail_seq = 0          # 成功解析的 detail 响应计数(判"点击是否触发了新详情")
        # —— 被动抓 querylist.json(翻页是 SPA 局部刷新,第2页起岗位在这个 XHR)——
        # 第1页数据在主文档 SSR(__BOSSCOMPANY__),点"下一页"只发 querylist.json?page=N
        # 换列表、不重载主文档。这里记 requestId,加载完存最新一条响应体供翻页后解析。
        self._query_reqs = {}        # requestId -> True(命中的 querylist 请求)
        self.last_querylist = ""     # 最近一条 querylist.json 响应体(翻页后读它)
        self._querylist_seq = 0      # 递增序号:上层据此判断"新的一页是否已到"

    async def start(self):
        self._reader = asyncio.create_task(self._loop())

    async def _loop(self):
        """读循环:命令回包按 id 唤醒 Future;被动记录主文档请求的加载完成。

        只订阅 Network 事件(不开 Runtime):
          - Network.requestWillBeSent + type=Document → 记本轮主文档 requestId
          - Network.loadingFinished 命中该 id → 置 _main_done,上层去取 body
        """
        try:
            while True:
                data = json.loads(await self.ws.recv())
                mid = data.get("id")
                if mid in self._pending:
                    fut = self._pending.pop(mid)
                    if not fut.done():
                        fut.set_result(data)
                    continue
                method = data.get("method")
                params = data.get("params") or {}
                if method in ('Target.targetCrashed', 'Target.targetDestroyed'):
                    raise RuntimeError(params.get('message') or '企业采集页面已退出')
                if method == "Network.requestWillBeSent":
                    if params.get("type") == "Document" and not self._main_req_id:
                        self._main_req_id = params.get("requestId") or ""
                elif method == "Network.responseReceived":
                    resp = params.get("response") or {}
                    u = resp.get("url", "")
                    rid = params.get("requestId")
                    # 点卡片触发的 JD 详情接口
                    if "seo/job/detail.json" in u:
                        self._detail_reqs[rid] = True
                    # 翻页触发的岗位列表接口(SPA 局部刷新,第2页起数据在这)
                    elif "brand/job/querylist.json" in u:
                        self._query_reqs[rid] = True
                elif method == "Network.loadingFinished":
                    rid = params.get("requestId")
                    if (self._main_req_id and self._main_done and
                            rid == self._main_req_id):
                        self._main_done.set()
                    elif rid in self._detail_reqs:
                        self._detail_reqs.pop(rid, None)
                        # 异步取 body 解析,不阻塞读循环
                        self._track_body(self._grab_detail(rid))
                    elif rid in self._query_reqs:
                        self._query_reqs.pop(rid, None)
                        self._track_body(self._grab_querylist(rid))
                elif method == 'Network.loadingFailed':
                    rid = params.get('requestId')
                    self._detail_reqs.pop(rid, None)
                    self._query_reqs.pop(rid, None)
        except Exception as error:
            self._set_failure(str(error) or '企业采集事件通道异常')

    def _set_failure(self, message):
        self._failure = message
        if self._main_done: self._main_done.set()
        for future in self._pending.values():
            if not future.done(): future.set_exception(RuntimeError(message))
        self._pending.clear()

    def _track_body(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._body_tasks.add(task)
        def done(completed):
            self._body_tasks.discard(completed)
            if not completed.cancelled():
                error = completed.exception()
                if error: self._set_failure(str(error))
        task.add_done_callback(done)

    async def cmd(self, method, params=None, use_session=True, timeout=25.0):
        """发一条命令等回包。use_session=True 时带上新标签的 sessionId。"""
        if self._failure: raise RuntimeError(self._failure)
        if use_session:
            check_page_command(method, allow_navigation=True)
            if not self.session_id:
                raise ValueError("企业采集页面尚未附加")
            if method == "Page.navigate" and not is_zhipin_page((params or {}).get("url", "")):
                raise ValueError("企业采集只允许导航到 BOSS 页面")
        elif method not in ("Target.createTarget", "Target.attachToTarget", "Target.closeTarget"):
            raise ValueError(f"企业采集不支持浏览器命令: {method}")
        elif method != "Target.createTarget" and (
                not self.target_id or (params or {}).get("targetId") != self.target_id):
            raise ValueError("企业采集只能附加或关闭自己创建的标签页")
        from crawler.electron_transport import ElectronConnection
        if isinstance(self.ws,ElectronConnection):
            return {'result':await self.ws.command(method,params,timeout)}
        self._mid += 1
        mid = self._mid
        msg = {"id": mid, "method": method, "params": params or {}}
        if use_session and self.session_id:
            msg["sessionId"] = self.session_id
        fut = asyncio.get_event_loop().create_future()
        self._pending[mid] = fut
        await self.ws.send(json.dumps(msg))
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(mid, None)
            return None

    async def open_tab(self, url: str = "about:blank") -> bool:
        """开新标签(默认空白页)并 attach。失败返回 False。
        直接带目标 URL 也行,但我们习惯先开空白页再 navigate,便于分类间复用同一标签。"""
        from crawler.electron_transport import ElectronConnection
        if isinstance(self.ws,ElectronConnection):
            self.target_id=self.ws.target_id;self.session_id=self.ws.lease;self._hosted_tab=True
            await self.cmd('Network.enable');await self.cmd('DOM.enable')
            return True
        if settings.embedded_browser:
            raise RuntimeError("桌面企业采集必须使用 Electron 宿主通道")
        r = await self.cmd("Target.createTarget", {"url": url}, use_session=False)
        if not r or "result" not in r:
            return False
        self.target_id = r["result"]["targetId"]
        a = await self.cmd("Target.attachToTarget",
                          {"targetId": self.target_id, "flatten": True},
                          use_session=False)
        if not a or "result" not in a:
            return False
        self.session_id = a["result"]["sessionId"]
        # 只开 Network(被动抓主文档 HTML/detail.json)+ DOM(读卡片/按钮坐标,点击用),
        # 绝不开 Runtime(见记忆 runtime-enable-detected)。DOM 域已验证安全(候选线同款)。
        await self.cmd("Network.enable")
        await self.cmd("DOM.enable")
        return True

    def _arm_html(self):
        """导航前复位主文档抓取状态:清上一轮 requestId,备好本轮完成事件。"""
        self._main_req_id = ""
        self._main_done = asyncio.Event()

    async def navigate(self, url: str):
        """导航当前新标签到目标页(导航前 arm 主文档抓取)。"""
        self._arm_html()
        await self.cmd("Page.navigate", {"url": url})

    async def get_main_html(self, wait: float = 12.0) -> str | None:
        """等本轮主文档响应体就绪,取其 HTML(被动,不 evaluate)。

        导航后调用:等 loadingFinished 置位(最多 wait 秒),再 getResponseBody。
        取不到返回 None(上层据此判残缺/失败)。
        """
        if not self._main_done:
            return None
        try:
            await asyncio.wait_for(self._main_done.wait(), timeout=wait)
        except asyncio.TimeoutError:
            if _DEBUG:
                print("[诊断] 等主文档响应体超时")
            return None
        r = await self.cmd("Network.getResponseBody",
                           {"requestId": self._main_req_id})
        if not r or "result" not in r:
            return None
        res = r["result"]
        body = res.get("body") or ""
        if res.get("base64Encoded"):
            import base64
            try:
                body = base64.b64decode(body).decode("utf-8", "ignore")
            except Exception:
                return None
        return body

    async def _grab_detail(self, request_id):
        """取 detail.json 响应体,解析 JD 正文,按 encryptId 存进 jd_by_id(被动)。"""
        r = await self.cmd("Network.getResponseBody", {"requestId": request_id})
        res = (r or {}).get("result")
        if not res:
            return
        body = res.get("body") or ""
        if res.get("base64Encoded"):
            import base64
            try:
                body = base64.b64decode(body).decode("utf-8", "ignore")
            except Exception:
                return
        try:
            d = json.loads(body)
        except (json.JSONDecodeError, TypeError):
            return
        if d.get("code") != 0:          # 软拦截/异常响应,不入 JD(避免污染)
            return
        ji = (d.get("zpData") or {}).get("jobInfo") or {}
        jid = str(ji.get("encryptId") or ji.get("encryptJobId") or "")
        pd = ji.get("postDescription") or ""
        if jid and pd:
            self.jd_by_id[jid] = pd
            self.detail_seq += 1     # 有新详情到达(判点击是否有响应,不受"之前抓过"干扰)

    async def _grab_querylist(self, request_id):
        """取 querylist.json 响应体存起来(翻页后上层解析它拿第N页岗位)。"""
        r = await self.cmd("Network.getResponseBody", {"requestId": request_id})
        res = (r or {}).get("result")
        if not res:
            return
        body = res.get("body") or ""
        if res.get("base64Encoded"):
            import base64
            try:
                body = base64.b64decode(body).decode("utf-8", "ignore")
            except Exception:
                return
        self.last_querylist = body
        self._querylist_seq += 1

    # —— DOM 定位:读元素坐标(无 Runtime,和候选线 safe_session 同款手法)——

    async def _refresh_doc(self) -> bool:
        """刷新 DOM 文档树(pierce 穿透 iframe)。performSearch 前必须先取一次。"""
        res = await self.cmd("DOM.getDocument", {"depth": -1, "pierce": True})
        if not res or "result" not in res or "root" not in res["result"]:
            return False
        return True

    async def _search_nodes(self, selector: str) -> list:
        """按 CSS selector 搜出命中 nodeId 列表(用完即弃搜索)。"""
        if not await self._refresh_doc():
            return []
        r = await self.cmd("DOM.performSearch",
                           {"query": selector, "includeUserAgentShadowDOM": True})
        res = (r or {}).get("result") or {}
        sid = res.get("searchId")
        cnt = res.get("resultCount", 0)
        if not sid or cnt <= 0:
            return []
        g = await self.cmd("DOM.getSearchResults",
                          {"searchId": sid, "fromIndex": 0, "toIndex": cnt})
        await self.cmd("DOM.discardSearchResults", {"searchId": sid})
        return ((g or {}).get("result") or {}).get("nodeIds", [])

    async def _outer_html(self, node_id: int) -> str:
        """取节点 outerHTML(DOM 域,不注入 JS)。"""
        r = await self.cmd("DOM.getOuterHTML", {"nodeId": node_id})
        return ((r or {}).get("result") or {}).get("outerHTML", "")

    async def _box_center(self, node_id: int) -> dict | None:
        """取节点 BoxModel 中心点(顶层视口坐标)。收起/不可见(尺寸0)返回 None。
        一并带回宽高,供点击时在卡片框内做随机抖动(避免每次砸同一像素=机器指纹)。"""
        r = await self.cmd("DOM.getBoxModel", {"nodeId": node_id})
        model = ((r or {}).get("result") or {}).get("model") or {}
        content = model.get("content")
        if not content or len(content) < 8:
            return None
        xs, ys = content[0::2], content[1::2]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w <= 0 or h <= 0:
            return None
        return {"x": round(sum(xs) / 4), "y": round(sum(ys) / 4),
                "w": round(w), "h": round(h)}

    @staticmethod
    def _html_to_text(outer: str) -> str:
        """outerHTML → 纯文本(去标签压空白),给卡片配对用。"""
        if not outer:
            return ""
        import re
        t = re.sub(r"<[^>]+>", "", outer)
        return re.sub(r"\s+", " ", t).strip()

    async def find_one(self, selector: str) -> dict | None:
        """定位第一个可见命中元素的中心坐标。找不到返回 None。"""
        for nid in await self._search_nodes(selector):
            c = await self._box_center(nid)
            if c:
                return c
        return None

    async def node_class(self, selector: str) -> str:
        """取第一个命中元素的 class 属性(判断 page-next 是否 disabled 用)。"""
        for nid in await self._search_nodes(selector):
            outer = await self._outer_html(nid)
            import re
            m = re.search(r'class="([^"]*)"', outer)
            if m:
                return m.group(1)
        return ""

    # —— Input 动作:真实鼠标点击/ESC(isTrusted=true,不依赖 Runtime)——

    async def real_click(self, x: float, y: float):
        """在顶层视口坐标 (x,y) 派发真实鼠标点击。定位移动+按下+松开,不做多步洪流。"""
        await self.cmd("Input.dispatchMouseEvent",
                      {"type": "mouseMoved", "x": x, "y": y})
        await asyncio.sleep(random.uniform(0.15, 0.4))
        base = {"button": "left", "clickCount": 1, "x": x, "y": y}
        await self.cmd("Input.dispatchMouseEvent", dict(base, type="mousePressed"))
        await asyncio.sleep(random.uniform(0.06, 0.14))
        await self.cmd("Input.dispatchMouseEvent", dict(base, type="mouseReleased"))

    async def press_escape(self):
        """派发真实 ESC 键(关详情面板兜底)。"""
        for typ in ("keyDown", "keyUp"):
            await self.cmd("Input.dispatchKeyEvent",
                          {"type": typ, "key": "Escape", "code": "Escape",
                           "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27})

    async def viewport_h(self) -> int:
        """取视口高度(判断元素是否在屏幕内)。取不到给保守默认。"""
        m = await self.cmd("Page.getLayoutMetrics", {})
        vv = ((m or {}).get("result") or {})
        vp = vv.get("cssVisualViewport") or vv.get("layoutViewport") or {}
        return round(vp.get("clientHeight") or vp.get("height") or 730)

    async def wheel(self, x, y, dy):
        """派发真实滚轮(Input.mouseWheel)。dy>0 向下,<0 向上。"""
        await self.cmd("Input.dispatchMouseEvent",
                      {"type": "mouseWheel", "x": x, "y": y,
                       "deltaX": 0, "deltaY": dy})

    async def scroll_to_visible(self, selector: str, index: int = 0) -> dict | None:
        """把第 index 个命中元素滚进视口,返回其(视口)中心坐标。滚不到返回 None。

        实测(2026-07-20)getBoxModel 返回【视口坐标】,随滚动变化;元素 y 落在
        [40, vh-40] 即可安全点击。卡片跨度大(15张~2100px)、下一页按钮在底部,
        都超出视口,点前必须先滚进来。逐步滚动,每次滚到目标附近。
        """
        vh = await self.viewport_h()
        for _ in range(40):
            centers = await self._centers(selector)
            if index >= len(centers):
                return None
            c = centers[index]
            y = c["y"]
            if 40 <= y <= vh - 40:
                # 已进视口:停一下"看一眼"再返回(真人滚到目标会停顿,不立即点)
                await asyncio.sleep(random.uniform(0.5, 1.1))
                return c
            # 不可见:每次只滚【一小步】(真人是连续小滚,不是一跳到位)。
            # 目标在下方就向下小滚,在上方就向上小滚;步长带随机,更像真人。
            if y > vh - 40:
                dy = random.uniform(220, 340)
            else:
                dy = -random.uniform(220, 340)
            await self.wheel(c.get("x") or 500, vh // 2, dy)
            # 每步之间停顿(真人滚轮有节奏,不是匀速刷)
            await asyncio.sleep(random.uniform(0.35, 0.7))
        return None

    async def _centers(self, selector: str) -> list:
        """命中元素按 y 排序的中心坐标列表(可见性由调用方用视口判断)。"""
        out = []
        for nid in await self._search_nodes(selector):
            c = await self._box_center(nid)
            if c:
                out.append(c)
        out.sort(key=lambda c: c["y"])
        return out

    async def close_tab(self):
        """收尾:关掉自己开的标签(不影响用户其它标签/浏览器)。"""
        if self.target_id and not self._hosted_tab:
            await self.cmd("Target.closeTarget",
                          {"targetId": self.target_id}, use_session=False)
        if self._reader:
            self._reader.cancel()
            await asyncio.gather(self._reader,return_exceptions=True)
        tasks = list(self._body_tasks)
        for task in tasks: task.cancel()
        if tasks: await asyncio.gather(*tasks, return_exceptions=True)
        self._body_tasks.clear()


async def collect_brand(brand_id: str, position_lv1: str = "",
                        detect_only: bool = False,
                        collect_jd: bool = False,
                        known_job_ids=None,
                        remote: str = "", ingest_key: str = "") -> dict:
    """开新标签导航到公司主页,从 page=1 翻到 hasMore=false 拿全量岗位。

    position_lv1 为空=拉全部职位类型;传 code 则只拉该类型(见 POSITION_TYPES)。

    detect_only=True:【探测分类】轻量模式,只 fetch 第1页拿该企业真实分类
    (positionList 第1页就全),拿到立刻停——不收岗位、不翻页。这是保护账号的
    关键(见记忆 crawl-restraint):探测绝不能像全量采集那样连翻几十页触发风控。
    """
    bws = 'electron' if settings.embedded_browser else await _browser_ws()
    if not bws:
        return {}

    all_jobs: dict[str, dict] = {}   # job_id 去重(翻页偶有重叠)
    # complete/expected_total:采集完整性,_collect_pages 里回填。探测模式默认完整。
    # login_required:开采时抓到的主文档是登录页=未登录,上层据此跳过任务+告警。
    state = {"brand_name": "", "position_list": [], "all_position_codes": [],
             "complete": True, "expected_total": 0, "login_required": False}

    async def read_state():
        """被动抓主文档 HTML → 本地还原 data[0] → 解析岗位入库,返回本页结果(或 None)。"""
        html = await conn.get_main_html()
        # 未登录判据:第1页主文档是登录页(被重定向)→ 标记,上层跳过+告警(纯被动,不加请求)
        if _looks_like_login(html):
            state["login_required"] = True
            print("[采集] 检测到登录页(BOSS未登录),停止本任务。")
        d0 = await asyncio.to_thread(data0_from_html, html) if html else None
        res = parse_jobs_from_data0(d0) if d0 else None
        if res is None:
            if _DEBUG:
                print(f"[诊断] 主文档还原失败,HTML 长度={len(html) if html else 0}")
            return None
        for j in res["jobs"]:
            all_jobs[j["job_id"]] = j
        if not state["brand_name"] and res["brand_name"]:
            state["brand_name"] = res["brand_name"]
        return res

    from crawler.electron_transport import ElectronConnection
    connection = ElectronConnection('company') if settings.embedded_browser else websockets.connect(
        bws,max_size=None,ping_interval=None,open_timeout=8)
    async with connection as ws:
        conn = _Conn(ws)
        await conn.start()
        if not await conn.open_tab():
            print("[错误] 开新标签失败。")
            return {}
        try:
            if detect_only:
                # 探测分类:导航到招聘职位页,被动抓 HTML → 还原 data[0] →
                # 读 brandJobInfo.positionList(真实分类,带 count,已过滤"全部")。
                # 彻底不再扫 DOM 文本——data[0] 里就是准确分类,老 bug(读全站字典
                # 吐一堆虚分类、count=0)从根上没了。
                await conn.navigate(f"https://www.zhipin.com/gongsi/job/{brand_id}.html")
                await asyncio.sleep(8.0)
                html = await conn.get_main_html()
                # 未登录判据:主文档是登录页(被重定向)→ 标记 login_required,上层跳过+告警
                if _looks_like_login(html):
                    state["login_required"] = True
                    print("[探测] 检测到登录页(BOSS未登录),跳过本任务。")
                d0 = await asyncio.to_thread(data0_from_html, html) if html else None
                res = parse_jobs_from_data0(d0) if d0 else None
                # 页面是否真加载:能还原出 data0 且有岗位结构即算加载成功
                state["page_loaded"] = res is not None
                if res and res.get("brand_name"):
                    state["brand_name"] = res["brand_name"]
                # parse_jobs_from_data0 已过滤 code=0("全部")、给出 name/code/count。
                # 这里再滤掉 count<=0(该公司此分类无岗位,存了是干扰)。
                cats = []
                all_codes = []   # 完整分类 code(含 count=0),供后端对账判"真消失"
                _seen_codes = set()   # 去重:BOSS 异常数据可能重复给同一 code,重复上报没意义
                for p in (res or {}).get("position_list", []):
                    _code = str(p.get("code") or "").strip()
                    if _code and _code not in _seen_codes:
                        _seen_codes.add(_code)
                        all_codes.append(_code)   # 不滤 count:对方返回的分类都算"还在"
                    if int(p.get("count") or 0) <= 0:
                        continue
                    cats.append({"code": p.get("code"), "name": p.get("name"),
                                 "count": int(p.get("count") or 0)})
                state["position_list"] = cats
                # 完整清单单独存:reconcile 用它区分"分类真被对方删(不在此列)"和
                # "分类还在只是当前 count=0(在此列)",避免误删临时没岗位的监控轨道。
                state["all_position_codes"] = all_codes
                if cats:
                    names = " ".join(f"{c['name']}({c['count']})" for c in cats)
                    print(f"[探测] 读到 {len(cats)} 个真实分类:{names}")
                elif state["page_loaded"]:
                    print("[探测] 页面已加载但无细分分类,走「全部」轨道采即可。")
                else:
                    print("[探测] 页面未加载成功(可能风控或brandId失效)。")
            else:
                await _collect_pages(conn, brand_id, position_lv1, all_jobs,
                                     state, read_state,
                                     collect_jd=collect_jd,
                                     known_job_ids=set(known_job_ids or []),
                                     remote=remote, ingest_key=ingest_key)
        finally:
            await conn.close_tab()  # 收尾关自己的标签

    return {"brand_id": brand_id, "brand_name": state["brand_name"],
            "jobs": list(all_jobs.values()),
            "position_list": state["position_list"],
            "all_position_codes": state.get("all_position_codes", []),  # 完整分类(含count=0),对账用
            "page_loaded": state.get("page_loaded", False),  # 探测:页面是否真加载成功
            "login_required": state.get("login_required", False),  # 未登录:上层跳过+告警
            "complete": state.get("complete", True),
            "expected_total": state.get("expected_total", 0)}


async def _collect_pages(conn, brand_id, position_lv1, all_jobs, state, read_state,
                         collect_jd: bool = False, known_job_ids=None,
                         remote: str = "", ingest_key: str = ""):
    """按分类采集 + 每页就地点击取 JD:
      仅第一页用 URL 导航打开分类页(正常的页面打开)→ 之后每页:
        1. 被动抓 HTML 还原 data0,拿本页岗位(含 securityId/lid)
        2. 【逐页云端校验】把本页 job_id 上报后端,拿回"缺 JD 需点开"的子集
        3. 逐个【真实点击】.job-card-box 卡片(仅缺 JD 的)→ 页面自己发 detail.json →
           被动抓 JD(referer/__zp_stoken__/签名头全是页面天然带的,和真人点开看 JD 一样);
           每个详情停留 8~15 秒,一遍没点全的补点最多 2 轮,本页目标齐了才翻页(不漏 JD)
        4. 【真实点击】下一页按钮 a[ka=page-next] 翻页(点击坐标框内抖动,不砸同一像素)
           末页判据 = page-next 的 class 含 disabled
    全程无 Runtime、无 evaluate、无合成 click,只用 DOM 读坐标 + Input 真实鼠标。
    """
    if not position_lv1:
        print("[采集] 未指定分类,按分类采是铁律,停止。")
        return
    if position_lv1 == "__ALL__":
        first_url = f"https://www.zhipin.com/gongsi/job/{brand_id}.html"
        print("[采集] 无细分分类公司,采「全部」在招岗位。")
    else:
        first_url = f"https://www.zhipin.com/gongsi/job/{position_lv1}/{brand_id}.html"

    state["complete"] = False
    state["expected_total"] = 0
    # 按分类采时,页面 job_count 是【全公司总数】不是本分类数(实测:销售类页也报219),
    # 不能当 expected_total(否则后端 <60% 校验会把本分类误判成残缺批)。
    # 只有采「全部」(__ALL__)时 job_count 才是真总数、可用。
    is_category = position_lv1 not in ("", "__ALL__")

    for page in range(1, MAX_PAGES + 1):
        # —— 读本页岗位 ——(数据源随页码不同:第1页SSR主文档,第2页起querylist XHR)
        res = await _read_page(conn, page, first_url, read_state)
        # 未登录:read_state 已置 login_required,立即停(别再翻页,页面全是登录页)
        if state.get("login_required"):
            break
        if res is None:
            print(f"[采集] 第 {page} 页读取失败,停止(本批标记为残缺)。")
            break
        total = res["job_count"]
        # 全部采:total 可信,存为 expected_total;分类采:total 是全站数,先不存,
        # 正常收工后用实际采到数当 expected_total(见下方收工分支)。
        if total and not is_category:
            state["expected_total"] = total
        for j in res["jobs"]:
            all_jobs[j["job_id"]] = j
        if not state["brand_name"] and res.get("brand_name"):
            state["brand_name"] = res["brand_name"]
        shown = (total or "?") if not is_category else "(分类,总数以实采为准)"
        print(f"[采集] 第 {page} 页:本页 {len(res['jobs'])} 个,累计 "
              f"{len(all_jobs)}/{shown}")
        _progress()   # 读完一页=有进展,喂心跳(免长任务被主循环卡死闸门误伤)

        # —— 每页就地点击取 JD ——(本页岗位逐个点开,被动抓 detail.json)
        # 取JD条件:collect_jd 开 且 非 --no-jd 全局跳过(调试用)。
        # known_job_ids=JD表已有JD的岗位,只对没采过JD的新岗位点开。
        # ok=False 只在【真风控】(连续多次点击无响应=页面掉线)时返回,此时后续页
        # 采不了、列表确实残缺,才 break 标残缺。JD 单纯没取全不返回 False(见
        # _collect_page_jds 末尾),不会拖累已采全的列表快照入库。
        page_clicked = 0     # 本页实际点开过几张卡片(0=没取JD或全是老岗位,翻页可快些)
        if collect_jd and not _SKIP_JD:
            page_ids = [j["job_id"] for j in res["jobs"]]
            # 逐页云端校验:把本页 job_id 上报后端,拿回"缺 JD 需点开"的子集。
            # 只点缺的,点完本页缺的全部拿到再翻页(见 _collect_page_jds)。
            need_ids = _page_jd_need(remote, ingest_key, brand_id,
                                     position_lv1, page_ids)
            ok, page_clicked = await _collect_page_jds(
                conn, page_ids, all_jobs, known_job_ids=known_job_ids or set(),
                need_ids=need_ids)
            if ok is False:
                print("[采集] 连续点击无响应,疑似风控(页面掉线),立即停止(本批标记为残缺)。")
                break

        # 收工判据:本页空,或(仅全部采时)已采满 totalCount
        if not res["jobs"] or (total and not is_category and len(all_jobs) >= total):
            print("[采集] 已采全(达 totalCount 或本页空),收工。")
            state["complete"] = True
            if is_category:
                state["expected_total"] = len(all_jobs)  # 分类:实采数即真总数
            break
        # querylist 带 hasMore,没有更多就收工(比翻到空页更早、更准)
        if res.get("has_more") is False and page >= 1:
            print("[采集] hasMore=false,已到末页,收工。")
            state["complete"] = True
            if is_category:
                state["expected_total"] = len(all_jobs)  # 分类:实采数即真总数
            break

        # —— 真实点击"下一页"翻页(SPA 局部刷新,发 querylist.json 换列表)——
        turned = await _click_next_page(conn)
        if not turned:
            print("[采集] 下一页不可点(已到末页),收工。")
            state["complete"] = True
            break
        # 翻页间真人节奏,分三档(默认从慢=克制,只在明确"没点卡片"时才提速):
        #   --no-jd 验证分页:8~15 秒(纯翻页调试,不碰卡片)
        #   取JD开 且 本页没点开任何卡片(全是老岗位/无新增):12~25 秒(只滑动浏览,不空等)
        #   其余一律 40~90 秒:含【默认 list-only 采集】(collect_jd=False)和【真点开过卡片取了JD】
        # 【关键】默认不取JD的常规采集必须留在 40~90s(风控命门,见记忆 crawl-restraint/
        # task-level-cooldown),绝不能因为"没点卡片"就把默认路径也提速——只有取JD开着、
        # 确实跳过了本页所有老岗位时,才没有"看JD"的动作、可以快些翻。
        if _SKIP_JD:
            await asyncio.sleep(random.uniform(8.0, 15.0))
        elif collect_jd and page_clicked == 0:
            await asyncio.sleep(random.uniform(12.0, 25.0))
        else:
            await asyncio.sleep(random.uniform(40.0, 90.0))
    else:
        print(f"[采集] 采满 {MAX_PAGES} 页仍未达 total,本批标记为残缺。")


async def _read_page(conn, page: int, first_url: str, read_state):
    """读第 page 页岗位。第1页:URL导航打开→抓SSR主文档→data0;第2页起:点击翻页
    后页面发的 querylist.json(SPA局部刷新),从 conn.last_querylist 解析。

    返回 parse 结果(jobs/job_count/has_more/brand_name),失败返回 None。
    """
    if page == 1:
        # 仅第一次用 URL 导航打开分类页(正常页面打开,天然合理)
        await conn.navigate(first_url)
        await asyncio.sleep(8.0)
        return await read_state()   # 闭包:抓主文档HTML→还原data0→parse_jobs_from_data0
    # 第2页起:翻页已由上一轮 _click_next_page 触发,数据在最近一条 querylist.json
    body = conn.last_querylist
    if not body:
        return None
    return parse_jobs(body)         # querylist.json 用老解析器(zpData.jobList)


def _page_jd_need(remote: str, ingest_key: str, brand_id: str,
                  position_lv1: str, page_ids: list) -> list | None:
    """逐页云端校验:把本页 job_id 上报后端,拿回【缺 JD 需点开】的子集 need_ids。

    后端查 JD 表:已有正文 或 已判空达阈值的算 have(不点),其余算 need(点)。
    未配后端/校验失败返回 None,上层退化为本地判据(按 known_job_ids 点非老岗位)。"""
    base = (remote or "").rstrip("/")
    if not base or not ingest_key or not page_ids:
        return None
    url = base + "/api/collect/company/page-jd-check"
    payload = {"brand_id": brand_id, "position_lv1": position_lv1,
               "job_ids": list(page_ids)}
    try:
        with httpx.Client(timeout=20) as client:
            resp = client.post(url, json=payload,
                               headers={"X-Ingest-Key": ingest_key})
            resp.raise_for_status()
            data = resp.json()
        need = [str(x) for x in (data.get("need_ids") or [])]
        print(f"[采集]   逐页校验:本页 {len(page_ids)} 个,缺 JD 需点开 {len(need)} 个。")
        return need
    except Exception as e:
        print(f"[采集]   逐页JD校验失败(退化为本地判据):{e}")
        return None


async def _collect_page_jds(conn, page_ids: list, all_jobs: dict,
                            known_job_ids=None, need_ids=None):
    """本页岗位逐个真实点击卡片取 JD,并做【逐页校验】:本页需取的 JD 全拿到(或确认空)
    再返回,让上层放心翻下一页,一页不漏。返回 (ok, clicked):
      ok=True 正常 / ok=False 疑似风控(点击后连续多次无响应=页面掉线);
      clicked=本页实际点开过的卡片数(供上层决定翻页节奏,0=本页没点=纯翻页浏览)。

    取哪些(目标集):
      need_ids 非 None(云端逐页校验成功)——只点 need_ids 里的岗位(后端确认缺 JD 的),
        其余(后端已有 JD 或已判空)一律不点,省点击、护账号。
      need_ids 为 None(校验失败退化)——本地判据:老岗位(known_job_ids)不点,其余点。

    每个详情停留 8~15 秒(模拟真人看 JD,用户要求)。一遍点完后,对仍缺 JD 的目标再补点
    最多 2 轮(滚不到/虚拟列表延迟导致漏点的,补回来),直到本页目标全部【取到 或 确认空】。

    风控判据【只认"真点击了却连续无响应"】(页面掉线):滚不到卡片是渲染抖动/虚拟列表
    延迟(非风控),绝不判风控——否则会把已采全的列表快照误当残缺丢弃。
    """
    known = known_job_ids or set()
    need = set(str(x) for x in need_ids) if need_ids is not None else None
    if not page_ids:
        return True, 0
    # 先确认本页有卡片(卡片超视口很正常,靠 scroll_to_visible 逐张滚进来点)
    cards0 = await conn._centers(".job-card-box")
    if not cards0:
        print("[采集]   本页找不到岗位卡片(.job-card-box),跳过取JD。")
        return True, 0   # 找不到卡片不算风控(可能选择器/渲染问题),不阻断列表采集
    n = min(len(cards0), len(page_ids))

    def _pd_now(jid):
        """当前已白捡到的 JD 正文(jd_by_id 或已回填 all_jobs),没有返回空串。"""
        return conn.jd_by_id.get(jid, "") or (all_jobs.get(jid) or {}).get("post_description", "")

    # 先把已白捡到的 JD 回填(页面首屏/翻页自动发的 detail,不点也算取到)
    for i in range(n):
        jid = page_ids[i]
        pd0 = _pd_now(jid)
        if pd0 and jid in all_jobs and not all_jobs[jid].get("post_description"):
            all_jobs[jid]["post_description"] = pd0

    # 本页要点的目标索引:已白捡到 JD 的不点;need 有则只点 need,否则只点非老岗位
    def _want(jid):
        if _pd_now(jid):
            return False
        return (jid in need) if need is not None else (jid not in known)
    targets = [i for i in range(n) if _want(page_ids[i])]

    clicked = 0
    no_resp_streak = 0   # 连续"点了却没等到新详情"次数(真掉线信号→判风控)
    done = set()         # 已取到 JD 或确认天生无正文的目标 jid(本页校验齐的判据)
    # 最多 3 轮(1 主 + 2 补):补点上一轮滚不到的,直到本页目标齐或补满收手
    for round_no in range(3):
        pend = [i for i in targets if page_ids[i] not in done and not _pd_now(page_ids[i])]
        if not pend:
            break
        if round_no > 0:
            print(f"[采集]   第{round_no}轮补点本页仍缺 JD 的 {len(pend)} 个岗位。")
        for i in pend:
            jid = page_ids[i]
            # 卡片可能在视口外,先滚进来现取坐标(坐标随滚动变,不能预存)
            center = await conn.scroll_to_visible(".job-card-box", index=i)
            if not center:
                # 滚不进视口=渲染抖动/虚拟列表延迟,【非风控】,下一轮再补。不动掉线计数。
                if _DEBUG:
                    print(f"[诊断]   idx{i}: 滚不进视口,下轮补(非风控)")
                continue
            # 点击前记 detail 计数:判"这次点击是否触发新详情"(不看 jid 在不在)
            seq_before = conn.detail_seq
            clicked += 1
            await _click_card(conn, center)
            # 轮询等这次点击触发的 detail.json 到达(最多 ~8 秒)
            hit = False
            for _ in range(16):
                if conn.detail_seq > seq_before:
                    hit = True
                    break
                await asyncio.sleep(0.5)
            pd = conn.jd_by_id.get(jid, "")
            if pd and jid in all_jobs:
                all_jobs[jid]["post_description"] = pd
            if hit:
                no_resp_streak = 0
                if pd:
                    done.add(jid)               # 取到正文,本目标校验齐
                else:
                    # 点开了、页面也回了,但正文空 = 天生无 JD 正文。打标回传(后端记
                    # probe_count,点满阈值后不再重点=空岗位止损),算本页确认过,不再补。
                    if jid in all_jobs:
                        all_jobs[jid]["jd_probed_empty"] = True
                    done.add(jid)
            else:
                no_resp_streak += 1   # 真点了却没响应=掉线信号(只有它判风控)
            _progress()   # 处理完一个岗位=有进展,喂心跳(取JD循环最耗时,必须在这喂)
            if _DEBUG:
                nm = (all_jobs.get(jid) or {}).get("job_name", "")
                print(f"[诊断]   {nm}: 触发新详情={hit} JD长={len(pd)} "
                      f"(detail_seq={conn.detail_seq})")
            # 单岗位停留 8~15 秒(模拟真人看 JD,用户明确要求)
            await asyncio.sleep(random.uniform(8.0, 15.0))
            # 连续 4 次【点了却无响应】= 页面真掉线(风控),立即中断本页
            if no_resp_streak >= 4:
                print(f"[采集]   连续 {no_resp_streak} 次点击无响应,疑似风控(页面掉线)。")
                return False, clicked
            # 岗位间歇(2~5 秒),不连续机械点击
            await asyncio.sleep(random.uniform(2.0, 5.0))

    got = len([i for i in targets if page_ids[i] in done or _pd_now(page_ids[i])])
    miss = len(targets) - got
    tip = f"(仍缺 {miss} 个:滚不到/网络抖动,非风控)" if miss else ""
    print(f"[采集]   本页目标 {len(targets)} 个,取到 JD {got} 个(实际点开 {clicked} 次){tip}。")
    # 走到这里=没触发"连续4次点击无响应"哨兵,页面是活的。目标没取全不算风控(滚不到/
    # 个别抖动,已补点2轮),绝不拖累【已采全的列表快照】入库(JD只是附加,列表才是核心)。
    return True, clicked


async def _click_card(conn, center: dict):
    """真实点击一张卡片(在卡片框内做坐标抖动,避免砸同一像素=机器指纹)。"""
    cw = center.get("w") or 380
    ch = center.get("h") or 130
    jx = random.uniform(-min(cw / 4, 90), min(cw / 4, 90))
    jy = random.uniform(-min(ch / 5, 26), min(ch / 5, 26))
    await conn.real_click(round(center["x"] + jx), round(center["y"] + jy))


async def _click_next_page(conn) -> bool:
    """真实点击"下一页"按钮 a[ka=page-next]。已到末页(class含disabled)返回 False。

    翻页是 SPA 局部刷新(实测 2026-07-20):点击只发 querylist.json?page=N 换列表,
    不重载主文档。所以:先记当前 querylist 序号 → 滚动到按钮进视口 → 真实点击 →
    等 querylist 序号+1(新一页数据已到)。下一轮 _read_page 从 last_querylist 读。
    按钮在页面底部、超视口,必须先滚进来(坐标是视口坐标,滚不进点不到)。
    """
    # 先判 disabled(末页):node_class 不依赖可见性,能直接读 class
    cls = await conn.node_class('a[ka="page-next"]')
    if not cls or "disabled" in cls:
        return False
    seq_before = conn._querylist_seq
    center = await conn.scroll_to_visible('a[ka="page-next"]', index=0)
    if not center:
        print("[采集]   下一页按钮滚不进视口,停止翻页。")
        return False
    # 按钮框内坐标抖动:绝不砸同一像素/几何中心(x/y 恒定=机器指纹,见记忆)。
    # 按钮比卡片小,抖动幅度按框尺寸收窄(留边不点到框外),仍确保每次落点不同。
    bw = center.get("w") or 40
    bh = center.get("h") or 24
    jx = random.uniform(-min(bw / 4, 12), min(bw / 4, 12))
    jy = random.uniform(-min(bh / 4, 6), min(bh / 4, 6))
    await conn.real_click(round(center["x"] + jx), round(center["y"] + jy))
    # 等这次点击触发的 querylist.json 到达(序号+1),最多 ~10 秒
    for _ in range(20):
        if conn._querylist_seq > seq_before:
            await asyncio.sleep(random.uniform(1.0, 2.0))   # 到了再稳一拍
            return True
        await asyncio.sleep(0.5)
    print("[采集]   翻页后未等到 querylist.json,停止(本批标记为残缺)。")
    return False


def _push(remote: str, key: str, data: dict) -> None:
    """把采到的岗位快照 POST 到后端入库。"""
    jobs = data.get("jobs") or []
    complete = bool(data.get("complete", False))
    expected_total = int(data.get("expected_total", 0) or 0)
    if not jobs and not (complete and expected_total == 0):
        print("[采集] 空结果但未确认页面总数为0,不推送(避免误判全员下架)。")
        return
    base = (remote or "").rstrip("/")
    if not base or not key:
        print("[错误] 缺 --remote 或 --key,无法推送。")
        sys.exit(1)
    url = base + "/api/ingest/company-jobs"
    payload = {"brand_id": data["brand_id"], "brand_name": data["brand_name"],
               "position_lv1": data.get("position_lv1", ""), "jobs": jobs,
               "position_list": data.get("position_list") or [],
               "complete": complete, "expected_total": expected_total}
    print(f"[推送] {len(jobs)} 个岗位 -> {url}")
    with httpx.Client(timeout=60) as client:
        resp = client.post(url, json=payload, headers={"X-Ingest-Key": key})
        resp.raise_for_status()
        r = resp.json()
    print(f"[完成] {r.get('message','')} batch={r.get('batch_id','')}"
          if r.get("success") else f"[失败] {r.get('message','推送被拒')}")


def main() -> None:
    from crawler.company_parser import resolve_position, POSITION_TYPES
    p = argparse.ArgumentParser(description="企业岗位监控采集(连9223,全量拉取推送)")
    p.add_argument("--brand-id", required=True, help="品牌标识(公司主页 URL 里的 brandId)")
    p.add_argument("--position", default="",
                   help="职位类型:中文名(如 技术)或 code(如 100000);空=全部。"
                        f"可选:{'/'.join(POSITION_TYPES)}")
    p.add_argument("--remote", default="http://localhost:8000", help="后端地址")
    p.add_argument("--key", default="", help="推送密钥(X-Ingest-Key)")
    p.add_argument("--no-push", action="store_true", help="只采不推(本地验证用)")
    p.add_argument("--detect", action="store_true",
                   help="探测分类:只取第1页真实分类,不翻页不收岗位(保护账号)")
    p.add_argument("--debug", action="store_true",
                   help="抓HTML/还原失败时打印诊断(排查用)")
    p.add_argument("--no-jd", action="store_true",
                   help="跳过点卡片取JD,只验证读列表+点击翻页(验证分页用,几分钟跑完)")
    p.add_argument("--collect-jd", action="store_true",
                   help="采集岗位JD正文(点开卡片取JD);不带此项则只采列表不取JD。"
                        "注意:单机CLI无后端增量基线,每次都对【全部】岗位点开取JD"
                        "(不像调度线只点新增),反复采同一企业点击量大,请克制、勿高频")
    args = p.parse_args()

    global _DEBUG, _SKIP_JD
    _DEBUG = args.debug
    _SKIP_JD = args.no_jd
    pos = resolve_position(args.position)

    # 探测分类:轻量模式,只打印真实分类,不推岗位快照
    if args.detect:
        print(f"[探测] 品牌={args.brand_id}(只取分类,不翻页)")
        data = asyncio.run(collect_brand(args.brand_id.strip(), pos, detect_only=True))
        plist = (data or {}).get("position_list") or []
        if not plist:
            print("[探测] 未探到分类(可能风控或brandId失效)。")
            return
        print(f"[探测] 企业={data.get('brand_name','')} 共 {len(plist)} 个真实分类:")
        for pp in plist:
            print(f"  - {pp.get('name','')}({pp.get('code','')}):{pp.get('count',0)} 个岗位")
        return

    jd_tip = "取JD" if args.collect_jd else "不取JD"
    tip = f"(职位类型 code={pos})" if pos else "(全部职位类型)"
    print(f"[采集] 品牌={args.brand_id} {tip} {jd_tip}")

    # 单机CLI无后端历史基线,--collect-jd 时 known_job_ids 传空=本次全量取JD。
    data = asyncio.run(collect_brand(args.brand_id.strip(), pos,
                                     collect_jd=args.collect_jd))
    if not data:
        print("[采集] 未采到数据,结束。")
        return
    jobs = data.get("jobs") or []
    complete_zero = (bool(data.get("complete", False)) and
                     int(data.get("expected_total", 0) or 0) == 0)
    if not jobs and not complete_zero:
        print("[采集] 未采到数据且无法确认真实零岗位,结束。")
        return
    # 记录本批的职位类型,后端据此按 (brand_id, position) 维度对比,
    # 避免"只拉技术岗"却误判其他类型全下架。
    data["position_lv1"] = pos
    print(f"[采集] 品牌={data['brand_name']} 共 {len(jobs)} 个在招岗位。")
    if args.no_push:
        print("[采集] --no-push,已跳过推送。")
        return
    _push(args.remote, args.key, data)


if __name__ == "__main__":
    try:
        main()
    except httpx.HTTPStatusError as e:
        print(f"[错误] 推送失败 HTTP {e.response.status_code}:{e.response.text[:200]}")
        sys.exit(1)
    except Exception as e:
        print(f"[错误] {e}")
        sys.exit(1)
