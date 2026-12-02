"""BOSS 爬取器(CDP 被动监听版)。

架构见项目记忆 cdp-fixed-port / crawl-restraint / boss-urls / boss-search-api:
- 不用 Playwright,不自己启动浏览器。浏览器由用户在 cmd 里手动起(端口 9222)。
- 用原始 websocket 连已有浏览器,被动拦截搜索接口 geeks.json 的响应。
- 【不自动翻页】:由用户在浏览器里手动搜索、翻页,爬取器只在一个时间窗口内
  被动收集,到时返回。这是最克制、最不易触发风控的方式。

搜索接口:/wapi/zpitem/web/boss/search/geeks.json (见 boss-search-api)
"""
import asyncio
import json
import random

from .parser import parse_candidates, parse_detail
from . import cdp
from . import dirty_check
from .trace import tracer
# 只保留 safe 路径用得到的:normalize_conditions(规整筛选条件)。
# 那些 build_*_js / *_JS 常量都是喂给旧 Runtime.evaluate 的,旧路径已删,不再 import。
# FILTER_GROUPS 在用到处(_safe_apply_filters)局部 import。
from .filters import normalize_conditions
from .launcher import launch_chrome
# 旧的 CdpSession(带 Runtime.enable/evaluate)已删除,候选人线只用无 Runtime 的 SafeSession。
from .safe_session import SafeSession
from .instance_lock import InstanceLock

# 搜索牛人列表接口(命中即解析)
GEEKS_API = "/wapi/zpitem/web/boss/search/geeks.json"
# 候选人详情接口(点开卡片才触发,含完整工作/项目/教育经历)
DETAIL_API = "/wapi/zpitem/web/boss/search/geek/info"

# 翻页硬上限(克制:再多也不允许,防止失控高频)
MAX_PAGES_HARD = 10
# 详情抓取的安全阀:不设人数上限(采多少人就抓多少),但设"连续找不到新卡片"的
# 最大重试次数,防止 DOM 卡住时死循环。真人一次采集页数有限,总量自然可控。
MAX_SCROLL_RETRY = 6

# —— 结果驱动采集参数(用户定) ——
# 脏比例熔断:累计处理满这么多"新人"(净+脏,不含库里已存在跳过的)作最小起算,
# 之后脏占比达阈值就停——说明这词采不出干净新人了。最小起算防前几个恰好脏就误停。
DIRTY_MIN_SAMPLE = 24        # 最小起算量(用户指定:24)
DIRTY_RATIO_STOP = 0.5       # 脏占比阈值(用户指定:50%,如24个里12脏)
# 结果驱动的滚动安全阀:连续这么多轮滚动都没有任何新卡片(净/脏/老人都没有),判到底收工。
RESULT_MAX_EMPTY = MAX_SCROLL_RETRY * 2
# 采尽熔断:累计跳过的"库里已有的老人"达到这么多就停——同筛选反复采时 BOSS 老返回
# 同一批人,跳过量堆到阈值说明这词在反复出老人,果断停,不空转到轮次上限(用户定:50 个)。
ALLKNOWN_SKIP_STOP = 50
# 结果驱动硬上限:防止目标数填太大或脏数据太多时无限滚,兜底封顶(真人不会翻这么多)。
RESULT_MAX_ROUNDS = 40


def _is_geeks_api(url: str) -> bool:
    return GEEKS_API in url


def _is_detail_api(url: str) -> bool:
    return DETAIL_API in url


import re as _re

# 从卡片 outerHTML 原文里抽 encryptGeekId,用于"点前就知道这人采过没"(seen_count
# 取样节流)。BOSS 卡片常把 id 放在这些位置(见 filters.py 旧探针实测的属性名):
#   data-geek-id / data-geekid / data-id 属性,或 a[href] 里 /geek/xxxxx.html。
# encryptGeekId 是字母数字混合的长串。抽不到返回 ""(退回文字指纹去重,不影响正确性)。
_GEEK_ID_PATTERNS = [
    _re.compile(r'data-geek-?id="([A-Za-z0-9_~-]{6,})"'),
    _re.compile(r'data-id="([A-Za-z0-9_~-]{8,})"'),
    _re.compile(r'/geek/([A-Za-z0-9_~-]{6,})\.html'),
    _re.compile(r'geekId["\s:=]+([A-Za-z0-9_~-]{8,})'),
]


def _extract_geek_id_from_html(outer: str) -> str:
    """从卡片 outerHTML 抽 encryptGeekId,抽不到返回空串。纯本地正则,不碰网络。"""
    if not outer:
        return ""
    for pat in _GEEK_ID_PATTERNS:
        m = pat.search(outer)
        if m:
            return m.group(1)
    return ""


class BossCrawler:
    """CDP 被动监听爬取器。无状态,不持有浏览器。"""

    async def check_browser(self) -> bool:
        """检查 9222 上是否有活着的浏览器"""
        return await cdp.is_browser_alive()

    async def launch(self) -> tuple[bool, str]:
        """启动带调试端口的 Chrome(脱离式,独立于后端存活)。

        若已有浏览器在跑,直接返回,不重复启动。
        """
        if await cdp.is_browser_alive():
            return True, "浏览器已在运行"
        return launch_chrome()

    async def check_login(self) -> bool:
        """检查是否已登录(纯读标签页 URL,不导航、不发请求,零风控敞口)。

        判据:已打开的标签页里有【zhipin 招聘正常页】(非登录/账号页)=已登录。
        未登录时 BOSS 把搜索页重定向到登录页,标签页 URL 会带 login 特征。
        - 没有浏览器 → 未登录。
        - 有 zhipin 页但【全是】login/user/verify 页 → 未登录(被弹去登录了)。
        - 有任一 zhipin 正常页 → 已登录。
        """
        if not await cdp.is_browser_alive():
            return False
        try:
            targets = await cdp.list_page_targets()
        except Exception:
            return False
        # 登录/账号/验证页特征:命中任一即视为"非正常招聘页"
        login_marks = ("login", "/user/", "safe/verify", "/web/user")
        for t in targets:
            url = (t.get("url", "") or "").lower()
            if not cdp.is_zhipin_page(url):
                continue
            if any(m in url for m in login_marks):
                continue   # 这是登录/账号页,不算已登录
            return True     # 有一个正常 zhipin 招聘页=已登录
        return False

    async def collect(self, keyword: str, seconds: int) -> list[dict]:
        """在 seconds 秒的时间窗口内被动收集候选人。

        用户需在这段时间里【手动】在浏览器搜索、翻页,触发 geeks.json。
        返回按 geek_id 去重的候选人列表。
        """
        if not await cdp.is_browser_alive():
            raise RuntimeError("未检测到浏览器(9222),请先在 cmd 里启动 Chrome")

        targets = [t for t in await cdp.list_page_targets()
                   if cdp.is_search_page(t.get("url", ""))]
        if not targets:
            raise RuntimeError("没有可监听的页面,请在浏览器里打开搜索页")

        collected: dict[str, dict] = {}

        def on_body(url: str, body: str):
            # 命中 geeks.json 的响应,解析入 collected(按 geek_id 去重)
            for c in parse_candidates(body, keyword):
                collected[c["geek_id"]] = c

        stop = asyncio.Event()
        # 并发监听所有已打开页面
        tasks = [
            asyncio.create_task(
                self._safe_listen(t.get("webSocketDebuggerUrl", t["id"]), on_body, stop)
            )
            for t in targets
        ]

        # 被动等待窗口期(不做任何主动请求)
        await asyncio.sleep(max(1, seconds))
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)

        return list(collected.values())

    async def search_collect_safe(
        self, keyword: str, conditions: dict, max_pages: int,
        unlimited_job: bool = True, auto_detail: bool = True,
        detail_plan=None, target_count: int = 0, known_ids_getter=None,
    ) -> tuple[list[dict], dict]:
        """【无 Runtime 版】自动搜索 + 筛选 + 结果驱动采集 + 详情,全程不开 Runtime。

        target_count>0 时走【结果驱动】(取代固定翻页):边滚边判脏+id去重+计数,
        采够 target_count 个净数据、或脏比例≥50%(最小起算24)、或到底,先到先停。
        known_ids_getter:采集前拉"库里已存在 geek_id"做跨任务去重的回调(agent 注入)。


        与 search_collect 的根本区别:全程不 evaluate、不 JS .click()。坐标全部走
        DOM 域(performSearch→getBoxModel)读,动作全部走 Input 域派发。浏览器级连接:
        页面 target 万一被销毁,主连接不断,能干净收工上报已采数据。
        流程:搜索(_safe_do_search)→ 筛选(_safe_apply_filters,有条件才做)→
              翻页(_safe_paginate)→ 详情(_safe_collect_details,auto_detail 时)。
        见记忆 runtime-enable-detected / safe-session-arch。
        """
        trace_path = tracer.start(
            f"[SAFE] kw={keyword} target={target_count} pages={max_pages} cond={conditions}")
        report = {"mode": "safe-no-runtime", "search": None, "apply": None,
                  "pages_loaded": 0, "stopped": "",
                  "detail_ok": 0, "detail_total": 0, "detail_note": "",
                  # 结果驱动统计:净入库/脏丢弃/跨任务已存在跳过/停止原因
                  "target_count": target_count, "clean_cnt": 0,
                  "dirty_cnt": 0, "skip_known": 0, "stop_reason": ""}

        if not await cdp.is_browser_alive():
            tracer.stop()
            raise RuntimeError("未检测到浏览器(9222),请先在 cmd 里启动 Chrome")

        # 找 zhipin 搜索页 target,取其 targetId(即 /json/list 的 id 字段)
        targets = await cdp.list_page_targets()
        search_t = next((t for t in targets
                         if cdp.is_search_page(t.get("url", ""))), None)
        if not search_t:
            tracer.stop()
            raise RuntimeError("没有 zhipin 搜索页,请在浏览器打开搜索页")
        target_id = search_t.get("id")
        tracer.act(f"[SAFE] 选定搜索页 target={str(target_id)[-12:]} "
                   f"url={str(search_t.get('url'))[-60:]}")

        pages = max(1, min(MAX_PAGES_HARD, max_pages))
        collected: dict[str, dict] = {}    # 只放【净新人】(去重后、判脏通过),即将入库的
        printed_first_list = {"done": False}
        # 跨任务去重:采集前拉一次"库里已存在 geek_id"。看到已存在的当没看见,直接跳过,
        # 不判脏、不计数、不入 collected——解决"同筛选反复采出同一批人"。失败退化为空集。
        known_ids: set[str] = set()
        if known_ids_getter:
            try:
                known_ids = set(known_ids_getter(keyword) or [])
                tracer.act(f"[SAFE] 跨任务去重:库里该词已存在 {len(known_ids)} 人,将跳过")
            except Exception as e:
                tracer.act(f"[SAFE] 拉已存在id失败(退化为不去重):{e}")
        seen_ids: set[str] = set()         # 本任务已处理过的 id(净+脏+已存在),防重复计数

        def on_body(url: str, body: str):
            """被动收 geeks.json:逐个候选人做【去重→判脏→计数/入库】。
            净新人进 collected;脏丢弃只计数;库里已存在或本任务见过的直接跳过。"""
            for c in parse_candidates(body, keyword):
                gid = c["geek_id"]
                if gid in seen_ids:
                    continue                   # 本任务已处理过,不重复
                if gid in known_ids:
                    seen_ids.add(gid)
                    report["skip_known"] += 1  # 跨任务已存在:当没看见
                    continue
                seen_ids.add(gid)
                # 判脏:列表字段找不到搜索词整体 → 脏,只计数不入库(不入 collected)
                if dirty_check.is_suspect_dirty(c, keyword):
                    report["dirty_cnt"] += 1
                    continue
                # 净新人:入 collected,计净数
                collected[gid] = c
                report["clean_cnt"] += 1
                if not printed_first_list["done"]:
                    printed_first_list["done"] = True
                    tracer.state(
                        "[SAFE][列表首个净新人·不点详情] "
                        f"姓名={c.get('name')} 活跃度={c.get('active_desc')} "
                        f"学历={c.get('degree')} 城市={c.get('city')} "
                        f"期望={c.get('expect_position')} 当前公司={c.get('company')}")

        sess = SafeSession(target_id, _is_geeks_api, on_body)
        await sess.__aenter__()
        try:
            await self._safe_do_search(sess, keyword, unlimited_job, report)
            # 有筛选条件才做(点确定会重发 geeks.json,本连接抓到)
            if conditions:
                await self._safe_apply_filters(sess, conditions, report)
            # target_count>0 走结果驱动(边滚边判够数/超脏就停);否则退回旧固定翻页(兼容)
            if target_count > 0:
                await self._safe_collect_until(sess, target_count, report)
            else:
                await self._safe_paginate(sess, collected, pages, report)
            # 详情:翻页采完后逐个点开抓 geek/info(可选)
            if auto_detail and collected and not sess.target_gone:
                # 【点前跳过已采老人】把本任务列表抓到的全部 geek_id 交给 detail_plan
                # 回调(agent 注入,查后端 seen_count),拿回"该跳过的老人"集合。回调
                # 缺失/异常一律退化为空集(照旧全点,不漏),绝不因规划失败卡住采集。
                skip_ids: set = set()
                if detail_plan:
                    try:
                        skip_ids = set(detail_plan(list(collected.keys())) or [])
                        tracer.act(f"[SAFE] 详情规划:{len(collected)} 人中跳过已采老人 "
                                   f"{len(skip_ids)} 人(seen_count 取样)")
                    except Exception as e:
                        tracer.act(f"[SAFE] 详情规划失败(退化为全点):{e}")
                tracer.act(f"[SAFE] 进入详情抓取,目标 {len(collected)} 人")
                try:
                    await self._safe_collect_details(sess, collected, report, skip_ids)
                except Exception as e:
                    report["detail_note"] = f"详情抓取异常: {e}"
                    tracer.act(f"[SAFE] 详情抓取异常:{e}")
        finally:
            # 求职状态汇总:从已抓详情里统计各求职状态人数,让报告一眼看清抓到没。
            # 求职状态只在详情 detail_json.apply_status(applyStatusContent),列表接口没有。
            seek_stat: dict[str, int] = {}
            for c in collected.values():
                dj = c.get("detail_json")
                if not dj:
                    continue
                try:
                    seek = (json.loads(dj) or {}).get("apply_status")
                except (json.JSONDecodeError, TypeError):
                    seek = None
                key = seek or "(未取到)"
                seek_stat[key] = seek_stat.get(key, 0) + 1
            report["seek_status_stat"] = seek_stat
            if seek_stat:
                tracer.state(f"[SAFE][求职状态汇总] {seek_stat}")
            tracer.act(f"[SAFE] 采集结束,共 {len(collected)} 人。关闭连接。")
            await sess.__aexit__()
            tracer.stop()
        report.pop("_printed_first_detail", None)  # 清掉内部标志,不污染回报
        report["trace_log"] = trace_path
        return list(collected.values()), report

    async def _safe_do_search(self, sess: SafeSession, keyword: str,
                              unlimited_job: bool, report: dict) -> None:
        """无 Runtime 自动搜索:DOM 读坐标 + Input 真实点击/输入。

        步骤:建连后真人级停顿 → 三击搜索框选中旧词 → 键入关键词 →
        (可选)点开"不限职位"下拉并选"不限职位"项 → 点搜索按钮 → 等首屏。
        每个坐标现读现点,读不到就跳过并记入报告(不抛异常,尽力而为)。
        """
        srpt = {"jobClicked": None}
        report["search"] = srpt
        # 建连后先"看一眼"(真人节奏),抹平"连上即高频操作"的机器指纹
        await asyncio.sleep(random.uniform(3.0, 6.0))

        # 【顺序调整,任务#1025 实测:关键词"半糖去冰"被截成"半糖"】
        # 根因:先输入关键词、再点"不限职位"下拉时,BOSS 前端把搜索框内容拿去做职位
        # 联想,选完职位后用词库里认识的短词("半糖")回填/截断了搜索框 → 关键词变短。
        # 修法:把"点不限职位"挪到"输入关键词之前"。不限职位下拉是独立控件、不依赖
        # 搜索框内容,先把它选好;之后再输入关键词,输入完不再碰下拉 → 关键词不被覆盖。

        # (a) 不限职位:点触发器展开 → 停顿等展开 → 点"不限职位"项(放在输入关键词之前)
        if unlimited_job:
            srpt["jobClicked"] = False
            trig = await sess.find_center(".search-job-list-C .ui-dropmenu-label")
            if trig:
                await asyncio.sleep(random.uniform(0.5, 1.0))
                await sess.real_click(trig["x"], trig["y"])
                tracer.act(f"[SAFE] 点开不限职位下拉 @({trig['x']},{trig['y']})")
                await asyncio.sleep(random.uniform(0.6, 1.2))  # 等展开动画,li 才有尺寸
                item = await sess.find_center(
                    ".search-job-list-C li[ka='search_select_job']", "不限职位")
                if item:
                    await sess.real_click(item["x"], item["y"])
                    srpt["jobClicked"] = True
                    tracer.act(f"[SAFE] 点『不限职位』项 @({item['x']},{item['y']})")
                else:
                    tracer.act("[SAFE] ⚠ 展开后未定位到『不限职位』项")
            else:
                tracer.act("[SAFE] ⚠ 未定位到不限职位下拉触发器")
            await asyncio.sleep(random.uniform(0.6, 1.2))

        # (b) 搜索框:三击选中旧词 → 真实键盘输入关键词(在选完不限职位之后)
        ixy = await sess.find_center(".search-input")
        if ixy:
            await sess.real_click(ixy["x"], ixy["y"], click_count=3)
            tracer.act(f"[SAFE] 三击聚焦搜索框 @({ixy['x']},{ixy['y']})")
            await asyncio.sleep(random.uniform(0.3, 0.6))
            await sess.type_text(keyword)
            srpt["typedKeyword"] = keyword  # 记录实际键入词,便于对账"搜索词是否变短"
            tracer.act(f"[SAFE] 键入关键词:{keyword!r}(共{len(keyword)}字)")
        else:
            tracer.act("[SAFE] ⚠ 未定位到搜索框(.search-input)")

        # (c) 点搜索按钮触发搜索
        sxy = await sess.find_center(".icon-search")
        if sxy:
            await asyncio.sleep(random.uniform(0.5, 1.0))
            await sess.real_click(sxy["x"], sxy["y"])
            tracer.act(f"[SAFE] 点搜索 @({sxy['x']},{sxy['y']})")
        else:
            tracer.act("[SAFE] ⚠ 未定位到搜索按钮(.icon-search)")
        # 纯等首屏 geeks.json 回来,期间不碰页面
        await asyncio.sleep(random.uniform(12.0, 20.0))
        tracer.state("[SAFE][搜索后] 首屏等待结束(采集计数见翻页阶段)")

    async def _safe_collect_details(self, sess: SafeSession, collected: dict,
                                    report: dict, skip_ids: set | None = None) -> None:
        """【阶段三·无 Runtime 详情】DOM 枚举卡片坐标 + Input 点开,被动抓 geek/info。

        不能再靠 evaluate 在 window 上存"已处理"集合(无 Runtime)。改用:
          - DOM 枚举 .card-inner 的 nodeId,逐个取 BoxModel 坐标 + geek_id + 文字指纹
          - 【点前跳过已采老人】skip_ids 是后端按 seen_count 算出的"该跳过"geek_id
            集合(已有详情且没到取样点)。卡片抽到的 gid 命中就不点,省下点击、护账号
          - 去重靠【响应体里的真实 geek_id】+ 卡片文字指纹双保险
        用户诉求:单任务【采全】不漏新人——不再因空转提前放弃,把可见区能滚出的新人
        都点到;只跳过 skip_ids 里的老人。连续多轮滚动都无新卡片(真到底)才收工。
        """
        skip_ids = skip_ids or set()
        target = len(collected)
        report["detail_total"] = target
        report["detail_skipped"] = 0        # 命中 seen_count 取样规则被跳过的老人数
        got_ids: set[str] = set()
        responses: list[tuple[str, str]] = []

        def on_detail(url: str, body: str):
            if _is_detail_api(url):
                responses.append((url, body))

        # 监听目标从 geeks.json 切成 geek/info(连接不动)
        sess.set_capture(_is_detail_api, on_detail)
        wx = 760                      # 卡片列点击用的横坐标(结果列大致中线)

        # 【任务#1028 实测:卡片一张没点到】翻页把列表滚到了底部,首批卡片全在视口
        # 上方(点击坐标 Y 全是负数=屏幕外)。详情开始前必须先滚回顶部,让第一张卡片
        # 回到可见区;之后走"点一张→小幅下滑→点下一张"的边点边滚节奏(见主循环末尾)。
        # 滚回顶部:连发几次大幅向上滚轮(负 delta)。
        for _ in range(8):
            await sess.wheel_scroll(wx, 400, delta_y=-1200)
            await asyncio.sleep(random.uniform(0.3, 0.6))
        await asyncio.sleep(random.uniform(1.5, 2.5))
        tracer.act("[SAFE] 详情前已滚回列表顶部")

        # 双重去重:gid(点后确认更准)+ 文字指纹(点前就有,抽不到 gid 时兜底)。
        # 已处理(点过 或 主动跳过的老人)都记进这两个集合,避免滚动后反复扫到同一人。
        done_fps: set[str] = set()
        done_gids: set[str] = set(skip_ids)   # 预置该跳过的老人,循环里直接略过不点
        empty_rounds = 0
        # 采全:空转容忍度放大(旧 6 太小,会在还没滚到底时就收工漏人)。连续这么多轮
        # 滚动都刷不出任何"该点的新卡片",才判定真到底。真人翻页有限,总量仍可控。
        MAX_EMPTY = MAX_SCROLL_RETRY * 2
        vp = await sess.viewport_size()
        vh = vp["height"]
        # 只点落在可见区内的卡片:Y 在 [80, vh-60] 之间(留出顶栏/底边余量),
        # 负 Y(屏幕上方)、超出 vh(屏幕下方)的都不点——那是点不到的坐标。
        y_min, y_max = 80, max(200, vh - 60)

        while empty_rounds < MAX_EMPTY:
            if sess.target_gone:
                report["detail_note"] = sess.target_gone_reason
                break
            cards = await self._safe_card_centers(sess)
            picked = None
            for c in cards:
                if c["y"] < y_min or c["y"] > y_max:
                    continue                       # 不在可见区,点不到,跳过
                gid = c.get("gid") or ""
                # 已点过 / 已判定跳过的老人:不再点。gid 优先(准),没抽到用指纹兜底。
                if gid and gid in done_gids:
                    # 命中"该跳过的老人":标记指纹避免下一轮又扫到,计一次跳过数
                    if c["fp"] not in done_fps:
                        done_fps.add(c["fp"])
                        if gid in skip_ids:
                            report["detail_skipped"] += 1
                    continue
                if c["fp"] in done_fps:
                    continue                       # 这个人已处理过
                picked = c
                break
            if not picked:
                # 可见区内没有"该点的新人"了 → 向下滚一屏,让后面的卡片进可见区
                empty_rounds += 1
                await sess.wheel_scroll(wx, 500, delta_y=650)
                await asyncio.sleep(random.uniform(2.0, 3.5))
                tracer.act(f"[SAFE] 可见区无待点新卡片,向下滚(空转 {empty_rounds}/{MAX_EMPTY})")
                continue
            empty_rounds = 0
            done_fps.add(picked["fp"])
            if picked.get("gid"):
                done_gids.add(picked["gid"])
            await self._safe_open_one_detail(sess, picked, collected, got_ids,
                                             responses, report)
            # 【边点边滚,更像真人】点完这张关掉后,小幅往下滑一点(约一张卡片高),
            # 把刚看过的推上去、下一个人带进可见区中部,而不是一屏点完再猛滚一屏。
            # 幅度 220~360px 接近单卡高度;下一轮枚举自然选到"下一个人"(靠上未点的)。
            await sess.wheel_scroll(wx, 500, delta_y=random.uniform(220, 360))
            await asyncio.sleep(random.uniform(0.8, 1.6))

        report["detail_ok"] = len(got_ids)
        report["detail_note"] = (
            f"采全模式收工:点开抓到详情 {len(got_ids)} 人,"
            f"按取样规则跳过老人 {report['detail_skipped']} 人")

    async def _safe_card_centers(self, sess: SafeSession) -> list[dict]:
        """枚举当前 DOM 里所有 .card-inner 的中心坐标 + 文字指纹,按 y 从小到大排。
        只取有有效尺寸(可见)的,收起/未渲染的自动跳过。
        返回 [{x, y, fp}]:fp 是卡片前 80 字文本(姓名+活跃度+履历摘要),用于跨滚动
        去重——虚拟列表滚动后同一屏幕 Y 会换成不同的人,靠 Y 去重会漏/重,靠内容才准。"""
        node_ids = await sess._search_nodes(".card-inner")
        cards = []
        for nid in node_ids:
            c = await sess._box_center(nid)
            if not c:
                continue
            # 一次 getOuterHTML 两用:剥文字指纹 + 正则抽 geek_id(点前判断该不该跳)
            outer = await sess._node_html(nid)
            c["fp"] = sess._html_to_text(outer)[:80]  # 文字指纹:够区分不同候选人
            c["gid"] = _extract_geek_id_from_html(outer)  # 抽不到为空,退回指纹去重
            cards.append(c)
        cards.sort(key=lambda c: c["y"])
        return cards

    async def _safe_open_one_detail(self, sess: SafeSession, center: dict,
                                    collected: dict, got_ids: set,
                                    responses: list, report: dict) -> None:
        """点开一张卡片(Input 真实点击其坐标),等 geek/info 回来,按真实 geek_id
        合并进 collected,读完 ESC 关闭。去重完全靠响应体里的 geek_id,不给 DOM 打标。"""
        cursor = len(responses)
        # 【坐标抖动】卡片都在同一列,中心 X 恒为 ~760;每次砸同一像素是机器指纹。
        # 在卡片框内做小幅随机偏移:X 抖 ±(卡宽的 1/4,封顶 90px),Y 抖 ±(卡高 1/5,
        # 封顶 26px),都留出边距不点到卡片边缘/相邻元素。点开详情靠"点中卡片任意处"
        # 即可,不必点正中心。
        cw = center.get("w") or 300
        ch = center.get("h") or 120
        jitter_x = random.uniform(-min(cw / 4, 90), min(cw / 4, 90))
        jitter_y = random.uniform(-min(ch / 5, 26), min(ch / 5, 26))
        px = round(center["x"] + jitter_x)
        py = round(center["y"] + jitter_y)
        await sess.real_click(px, py)
        # 带上卡片文字指纹,让日志能看出"点的是谁"(便于核对有没有点空)
        fp = (center.get("fp") or "")[:24]
        tracer.act(f"[SAFE] 点开卡片 @({px},{py}) 中心=({center['x']},{center['y']}) 卡片={fp!r}")
        # 等本次点击触发的 geek/info 到达(最多轮询若干次,拿到新响应再多等一拍)
        got_new = False
        quiet = 0
        for _ in range(24):
            while cursor < len(responses):
                _url, body = responses[cursor]
                cursor += 1
                parsed = parse_detail(body)
                if not parsed or parsed["geek_id"] not in collected:
                    continue
                gid = parsed["geek_id"]
                collected[gid]["detail_json"] = json.dumps(
                    parsed["detail"], ensure_ascii=False)
                if gid not in got_ids:
                    got_ids.add(gid)
                    report["detail_ok"] = len(got_ids)
                    got_new = True
                    quiet = 0
                    # 诊断输出:直接在 trace 里打出求职状态,便于确认"离职-随时到岗"
                    # 这类状态是否被抓到(列表接口没有,只有详情 applyStatusContent 才有)。
                    det = parsed["detail"] or {}
                    seek = det.get("apply_status") or "(无求职状态)"
                    nm = collected[gid].get("name") or gid[:8]
                    active = collected[gid].get("active_desc") or "(无活跃度)"
                    tracer.act(f"[SAFE] 抓到详情 {nm}:求职状态={seek} | 活跃度={active}")
                    # 第一个抓到详情的人,打印一次详情全貌,与"列表首人"对照:
                    # 让你直观看到"点了详情比不点多了什么"(求职状态/自我描述/经历)。
                    if not report.get("_printed_first_detail"):
                        report["_printed_first_detail"] = True
                        we = det.get("work_exp") or []
                        pe = det.get("proj_exp") or []
                        ee = det.get("edu_exp") or []
                        tracer.state(
                            "[SAFE][详情首人·点了详情] "
                            f"姓名={nm} 求职状态={seek} 活跃度={active} "
                            f"活跃时间={det.get('active_time')} 年龄={det.get('age_desc')} "
                            f"工作年限={det.get('work_year_desc')} "
                            f"自我描述={(det.get('self_desc') or '')[:60]} "
                            f"工作经历{len(we)}段 项目{len(pe)}个 教育{len(ee)}段")
                        if we:
                            w0 = we[0]
                            tracer.state(
                                "[SAFE][详情首人·首段工作] "
                                f"公司={w0.get('company')} 职位={w0.get('position')} "
                                f"{w0.get('start')}~{w0.get('end')} "
                                f"职责={(w0.get('responsibility') or '')[:60]}")
            if got_new:
                quiet += 1
                if quiet >= 4:        # 拿到新响应后再留 2 秒接住同批/迟到响应
                    break
            await asyncio.sleep(0.5)
        # 面板打开后停留"看一眼简历"再关(按用户要求缩短:单张节奏 5~15s)。
        # 读简历停留 4~9s + 关后歇 2~5s ≈ 单张 6~14s,落在 5~15s 区间。
        await asyncio.sleep(random.uniform(4.0, 9.0))
        # 关闭详情面板:先找关闭按钮,没有就 ESC 兜底
        close = await sess.find_center(".icon-close")
        if close:
            await sess.real_click(close["x"], close["y"])
        else:
            await sess.press_escape()
        # 关掉后歇一会再看下一个(不连续机械操作)
        await asyncio.sleep(random.uniform(2.0, 5.0))

    async def _safe_apply_filters(self, sess: SafeSession, conditions: dict,
                                  report: dict) -> None:
        """【阶段二·无 Runtime 筛选】DOM 定位筛选项 + Input 精确点选 + 点确定。

        BOSS 筛选区在同源 iframe(pierce 文档已含)。每个维度在 FILTER_GROUPS 里有
        选项元素 class(item)。步骤:
          1) 若"更多筛选"面板未展开,点 .more-options-trigger 展开
          2) 逐条:按 `.{item}` selector + exact_text 精确匹配定位选项,Input 点它
             (精确匹配避免"26年毕业"误中"26年后毕业"、"男"误中含男字文案)
          3) 点 .more-options-footer 里文字为"确定"的按钮 → BOSS 重发 geeks.json
        点确定后长停顿等结果重建 + 首屏回来(真人盯着看十几秒),期间不碰页面。
        """
        from .filters import FILTER_GROUPS
        applied = []
        report["apply"] = {"applied": applied, "confirmed": False}

        # 1) 展开"更多筛选"面板。
        # 【坑,任务#1024 实测】不能用 exists(".more-options-body") 判断是否已展开:
        # BOSS 的 .more-options-body 节点常驻 DOM(收起态也在,只是折叠/隐藏),exists
        # 只看节点在不在、不看可见性 → 永远 True → 跳过展开 → 面板实际收起 → 里面选项
        # 和"确定"按钮都是 0 尺寸 → _box_center 返回 None → 定位全失败(采到人但筛选没生效)。
        # 改用"能否取到 footer '确定'按钮的可见坐标"判断:取得到=面板真展开(可见有尺寸),
        # 取不到=收起,才点 .more-options-trigger 展开。find_center 已过滤 0 尺寸元素。
        if not await sess.find_center(".more-options-footer *", exact_text="确定"):
            trig = await sess.find_center(".more-options-trigger")
            if trig:
                await sess.real_click(trig["x"], trig["y"])
                tracer.act(f"[SAFE] 点开更多筛选 @({trig['x']},{trig['y']})")
                await asyncio.sleep(random.uniform(1.2, 2.2))  # 等面板展开动画
            else:
                tracer.act("[SAFE] ⚠ 未定位到更多筛选触发器,尝试直接找选项")

        # 2) 逐条精确点选。多选维度值是列表,单选是字符串,统一拍平成 (维度, 文字)
        for key, val in conditions.items():
            spec = FILTER_GROUPS.get(key)
            if not spec:
                continue
            texts = val if isinstance(val, list) else [val]
            for t in texts:
                # 选项元素:同一 item class 在多个维度行里都有,靠 exact_text 精确锁定
                center = await sess.find_center(f".{spec['item']}", exact_text=t)
                ok = bool(center)
                if center:
                    await asyncio.sleep(random.uniform(0.4, 0.9))  # 点选前"看一眼"
                    await sess.real_click(center["x"], center["y"])
                    tracer.act(f"[SAFE] 点筛选项 {key}={t!r} @({center['x']},{center['y']})")
                else:
                    tracer.act(f"[SAFE] ⚠ 未定位到筛选项 {key}={t!r}")
                applied.append({"key": key, "text": t, "ok": ok})
                await asyncio.sleep(random.uniform(0.3, 0.7))

        # 3) 点"确定"提交筛选
        confirm = await sess.find_center(".more-options-footer *", exact_text="确定")
        if confirm:
            await asyncio.sleep(random.uniform(0.6, 1.4))
            await sess.real_click(confirm["x"], confirm["y"])
            report["apply"]["confirmed"] = True
            tracer.act(f"[SAFE] 点确定提交筛选 @({confirm['x']},{confirm['y']})")
        else:
            tracer.act("[SAFE] ⚠ 未定位到确定按钮(面板可能未展开)")
        # 确定后页面重建 + 重发 geeks.json,真人此刻盯着新结果看十几秒,别高频操作
        await asyncio.sleep(random.uniform(12.0, 20.0))
        tracer.state(f"[SAFE][筛选后] applied={applied} confirmed={report['apply']['confirmed']}")

    @staticmethod
    def _should_stop_collect(target: int, clean: int, dirty: int) -> tuple[bool, str]:
        """结果驱动停止判定(纯函数,便于单测)。返回 (是否停, 原因)。

        规则(用户定):
          1) 净入库满目标 → 停(正常完成)
          2) 累计新人(净+脏)满最小起算 24 且 脏占比≥50% → 停(熔断:采不出干净新人)
        两者谁先到都停。最小起算防前几个恰好脏就误停。"""
        if clean >= target:
            return True, f"采够目标净数据 {clean}/{target}"
        seen = clean + dirty
        if seen >= DIRTY_MIN_SAMPLE and dirty >= seen * DIRTY_RATIO_STOP:
            return True, (f"脏比例熔断:已处理 {seen} 个新人,脏 {dirty} "
                          f"占比 {dirty / seen:.0%}≥{DIRTY_RATIO_STOP:.0%}")
        return False, ""

    async def _safe_collect_until(self, sess: SafeSession,
                                  target: int, report: dict) -> None:
        """【结果驱动采集】取代固定翻页:滚一屏→等被动 geeks.json 回来(on_body 已实时
        判脏+去重+计数,数据经闭包写进外层 collected,本函数只管"何时停")→查停止条件。
        采够目标净数据、或脏比例≥50%(最小起算24)、或连续多轮只见老人(采尽)、或滚到底,
        先到先停。滚动节奏沿用翻页那套长停顿,风控克制不变(结果驱动只改"何时停",不提速)。
        """
        wx, wy = 760, 500
        empty_rounds = 0            # 连续"完全没新卡片(净/脏/老人都没涨)"轮数=真到底
        last_total = -1             # 上轮累计"净+脏+跳过老人"总量,判本轮有无任何新卡片
        try:
            for rnd in range(RESULT_MAX_ROUNDS):
                if sess.target_gone:
                    report["stop_reason"] = sess.target_gone_reason
                    break
                # 停止条件1:够数 / 脏比例熔断(首屏搜索已可能采到人,进循环先判一次)
                stop, why = self._should_stop_collect(
                    target, report["clean_cnt"], report["dirty_cnt"])
                if stop:
                    report["stop_reason"] = why
                    tracer.act(f"[SAFE] 停止采集:{why}")
                    break
                # 停止条件2:采尽熔断——跳过的库里老人累计达阈值。同筛选反复采时 BOSS 老
                # 返回同一批人,跳过量堆到 50 说明这词在反复出老人,果断停,不空转到上限。
                if report["skip_known"] >= ALLKNOWN_SKIP_STOP:
                    report["stop_reason"] = (
                        f"已跳过库里老人 {report['skip_known']}≥{ALLKNOWN_SKIP_STOP},该词已采尽")
                    tracer.act(f"[SAFE] 停止采集:{report['stop_reason']}")
                    break
                tracer.act(f"[SAFE] 结果驱动 第{rnd + 1}轮:净{report['clean_cnt']}/"
                           f"{target} 脏{report['dirty_cnt']} 跳过已存在{report['skip_known']}")
                # 滚一屏触发下一批加载(多滚几段把当前批滚到底)
                for _ in range(3):
                    await sess.wheel_scroll(wx, wy, delta_y=700)
                    await asyncio.sleep(random.uniform(0.6, 1.2))
                report["pages_loaded"] += 1
                # 长停顿等 geeks.json 回来 + on_body 处理(翻页是高危动作,宁慢勿快)
                await asyncio.sleep(random.uniform(40.0, 90.0))
                # 有无任何新卡片:净+脏+跳过老人 总量涨了就算有进展(含只翻出老人的情况)。
                total_now = report["clean_cnt"] + report["dirty_cnt"] + report["skip_known"]
                if total_now <= last_total:
                    empty_rounds += 1
                    tracer.act(f"[SAFE] 本轮无任何新卡片(连续{empty_rounds}/{RESULT_MAX_EMPTY})")
                    if empty_rounds >= RESULT_MAX_EMPTY:
                        report["stop_reason"] = "连续滚动无新增,已到列表底部"
                        break
                else:
                    empty_rounds = 0
                last_total = total_now
            else:
                report["stop_reason"] = f"达到轮次上限 {RESULT_MAX_ROUNDS}"
        except Exception as e:
            report["stop_reason"] = f"采集中断(已保留净数据):{e}"
            tracer.act(f"[SAFE] 结果驱动中断:{e}")
        # 收尾再判一次停止原因(循环因 target_gone 等 break 时补上)
        if not report["stop_reason"]:
            report["stop_reason"] = f"净{report['clean_cnt']} 脏{report['dirty_cnt']}"
        report["stopped"] = report["stop_reason"]
        tracer.state(f"[SAFE][结果驱动结束] 净{report['clean_cnt']} 脏{report['dirty_cnt']} "
                     f"跳过已存在{report['skip_known']} 因:{report['stop_reason']}")

    async def _safe_paginate(self, sess: SafeSession, collected: dict,
                             pages: int, report: dict) -> None:
        """滚轮翻页:向下滚触发虚拟列表加载下一批,被动抓 geeks.json。
        无 evaluate:滚轮不需要坐标计算;每页长停顿;连续无新增即到底。"""
        STALE_LIMIT = 2
        stale = 0
        # 结果区大致中点:滚轮命中该坐标下的元素(含 iframe 内结果列表),无需读坐标
        wx, wy = 760, 500
        try:
            for i in range(pages):
                if sess.target_gone:
                    report["stopped"] = sess.target_gone_reason
                    break
                prev_n = len(collected)
                tracer.act(f"[SAFE] 翻页 第{i + 1}次:滚轮向下(当前已采{prev_n}人)")
                # 一次翻页多滚几段,把当前批次滚到底触发下一批加载
                for _ in range(3):
                    await sess.wheel_scroll(wx, wy, delta_y=700)
                    await asyncio.sleep(random.uniform(0.6, 1.2))
                report["pages_loaded"] += 1
                # 页间长停顿 40~90s:翻页是高危动作,宁慢勿快
                await asyncio.sleep(random.uniform(40.0, 90.0))
                tracer.state(f"[SAFE][翻页{i + 1}后] 已采={len(collected)}人")
                if len(collected) <= prev_n:
                    stale += 1
                    tracer.act(f"[SAFE] 本次无新增(连续{stale}/{STALE_LIMIT})")
                    if stale >= STALE_LIMIT:
                        report["stopped"] = "连续滚动无新增,已到列表底部"
                        break
                else:
                    stale = 0
            else:
                report["stopped"] = f"达到设定页数 {pages}"
        except Exception as e:
            report["stopped"] = f"翻页中断(已保留已采数据):{e}"
            tracer.act(f"[SAFE] 翻页中断:{e}")
        await asyncio.sleep(3.0)
        tracer.state(f"[SAFE][翻页结束] 已采={len(collected)}人")

    @staticmethod
    async def _safe_listen(ws_url, on_body, stop):
        """包一层异常保护,单个页面监听出错不影响整体"""
        try:
            await cdp.listen_responses(ws_url, _is_geeks_api, on_body, stop)
        except Exception:
            pass


def _safe_json(val):
    """evaluate 返回的 JSON 字符串安全解析,失败返回 None"""
    import json
    if not val:
        return None
    try:
        return json.loads(val)
    except (json.JSONDecodeError, TypeError):
        return None


# 全局单例
crawler = BossCrawler()
