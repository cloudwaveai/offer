"""本地采集守护:常驻轮询云端任务队列,领到就用本机 Chrome 采集,回传结果。

这是采集遥控台的本地一半。云端网页只负责下发任务(写 collect_task 表)+ 看进度;
真正的采集(碰 BOSS 登录态、开浏览器)只能在本机,由这个守护干。

整套循环:
1. 轮询 GET /api/collect/tasks/next(带密钥 + 节点标识),领一条任务;
2. 没任务就 sleep 后再轮询(轮询本身会给云端"点亮"在线灯);
3. 领到任务 -> normalize 筛选条件 -> crawler.search_collect 采集;
4. 采到的候选人走 POST /api/ingest/candidates 入库(复用现成入口);
5. POST /api/collect/tasks/{id}/result 回报结果(done/failed + 报告 + 入库数)。

前提(和 collect.py 一致):
- 先跑 start_browser.py 起 Chrome 并登录 BOSS(登录态在本机 browser_data);
- config.toml 配好云端地址 remote_api_url 和密钥 ingest_key。

用法:
  python agent.py                # 默认 15 秒轮询一次
  python agent.py --interval 30  # 自定义轮询间隔(秒)
  python agent.py --once         # 只领一条任务干完就退(调试用)
"""
import argparse
import asyncio
import random
import sys
import threading
import time

import httpx

from crawler.config import settings
from crawler import crawler, keep_awake
from crawler.filters import normalize_conditions


def _hostname() -> str:
    """本机主机名,给云端做生成 id 的前缀 + 节点列表展示。"""
    import socket
    try:
        return socket.gethostname() or "node"
    except Exception:
        return "node"


def _ensure_node_id(client: httpx.Client, base: str) -> str:
    """确保拿到节点 id:本地有(config 配的或之前落盘的)就用;没有就打一次心跳,
    云端生成唯一 id 下发,落盘复用。id 存 node_state.json,不受替换 config.toml 影响。

    云端不可达时用主机名临时兜底(本轮先跑着,下轮再注册);正常联网首次即拿到云端 id。
    """
    from crawler import node_state
    nid = node_state.get_node_id(settings._config_node_id)
    if nid:
        return nid
    # 本地无 id:向云端注册(node_id 传空),云端生成唯一 id 返回
    try:
        resp = client.post(base + "/api/collect/heartbeat",
                           json={"node_id": "", "hostname": _hostname(),
                                 "caps": settings.caps_str},
                           headers={"X-Ingest-Key": settings.ingest_key})
        resp.raise_for_status()
        assigned = (resp.json() or {}).get("node_id", "").strip()
        if assigned:
            node_state.save_node_id(assigned)
            return assigned
    except Exception as e:
        print(f"[守护] 向云端注册节点失败(用主机名临时兜底,下轮重试):{e}")
    return _hostname()


def _base_url() -> str:
    base = (settings.remote_api_url or "").rstrip("/")
    if not base:
        print("[错误] config.toml 未配 remote_api_url(云端地址)。")
        sys.exit(1)
    if not settings.ingest_key:
        print("[错误] config.toml 未配 ingest_key(推送密钥)。")
        sys.exit(1)
    return base


# 节点侧所有请求都带这个密钥头(和云端 verify_ingest_key 对应)
# X-Node-Caps 声明本节点能力,云端据此只派匹配类型的任务
def _headers(node_id: str) -> dict:
    return {"X-Ingest-Key": settings.ingest_key, "X-Node-Id": node_id,
            "X-Node-Caps": settings.caps_str}


def _push_candidates(client: httpx.Client, base: str, node_id: str,
                     keyword: str, items: list, task_id: int = 0) -> int:
    """把采到的候选人推送入库,返回入库数。空数据直接返回 0。

    task_id:遥控任务采集时传入,后端据此建任务-候选人关联(留痕采了谁)。
    """
    if not items:
        return 0
    url = base + "/api/ingest/candidates"
    payload = {"keyword": keyword, "items": items}
    if task_id:
        payload["task_id"] = task_id
    resp = client.post(url, json=payload, headers=_headers(node_id))
    resp.raise_for_status()
    data = resp.json()
    return int(data.get("ingested", 0)) if data.get("success") else 0


def _report(client: httpx.Client, base: str, node_id: str, task_id: int,
            success: bool, message: str, ingested: int) -> None:
    """回报任务结果给云端。"""
    url = f"{base}/api/collect/tasks/{task_id}/result"
    payload = {"success": success, "message": message[:500],
               "ingested": ingested, "node_id": node_id}
    try:
        client.post(url, json=payload, headers=_headers(node_id))
    except Exception as e:
        print(f"[回报] 失败(不影响采集):{e}")


async def _run_task(client: httpx.Client, base: str, node_id: str, task: dict,
                    liveness: dict | None = None) -> str:
    """执行一条任务:按 mode 分派。search=招聘候选人;company=企业岗位监控;ocr=简历识别。
    返回实际执行的 mode,供主循环决定任务级冷却时长。

    liveness:主循环的存活时间戳 dict。company 采集任务耗时不定(全量取JD可能很久),
    把它注入 company_collect 的进度钩子——采集每翻一页/点开一个岗位就刷新它,让心跳线程
    确认"主循环还在正常干活"、不误判卡死停心跳(否则长任务会被20分钟闸门误伤)。"""
    mode = (task.get("mode") or "search").strip()
    if mode == "company":
        # 注入进度钩子:采集有进展就把 liveness 时间戳往前推(见 company_collect._progress)
        import time as _time
        import company_collect
        if liveness is not None:
            company_collect.set_progress_hook(
                lambda: liveness.__setitem__("at", _time.monotonic()))
        try:
            await _run_company_task(client, base, node_id, task)
        finally:
            company_collect.set_progress_hook(None)   # 跑完清除,不留悬挂钩子
        return "company"
    if mode == "ocr":
        _run_ocr_task(client, base, node_id, task)
        return "ocr"
    await _run_search_task(client, base, node_id, task)
    return "search"


async def _run_company_task(client: httpx.Client, base: str, node_id: str, task: dict) -> None:
    """企业监控任务:连 9223 开新标签,逐轨道采集该企业各分类岗位,推送入库。

    一条任务覆盖该企业所有已开分类轨道(params.tracks),不再按分类拆多条任务。
    轨道间自带冷却(防风控),探测分类仍为单轨道轻量操作。
    """
    import random as _random, asyncio as _asyncio
    task_id = task["id"]
    params = task.get("params") or {}
    brand_id = (params.get("brand_id") or "").strip()
    detect_only = bool(params.get("detect_only"))
    collect_jd = not detect_only
    if not brand_id:
        _report(client, base, node_id, task_id, False, "company任务缺brand_id", 0)
        return
    # 解析轨道列表:新格式 params.tracks=[{position_lv1,known_job_ids}],兼容旧单轨道格式
    tracks = params.get("tracks") or []
    if not tracks and (params.get("position_lv1") or ""):
        # 兼容旧任务(单轨道):包装成 tracks 数组
        tracks = [{"position_lv1": params.get("position_lv1") or "",
                   "known_job_ids": params.get("known_job_ids") or []}]
    # 【探测任务修复】探测(detect_only)走旧单分类路径下发:params 只有 position_lv1=""
    # (空),没有 tracks。若不补一条占位轨道,下面按轨道循环会 0 次迭代 → 探测逻辑
    # (在循环体内)永远进不去 → 直接汇报"0轨道,共0岗"、页面根本不打开。探测不需要
    # 具体分类(只拿第1页全量 positionList),占位 pos 用 "__detect__" 即可,循环体内
    # detect_only 分支拿第一轨就回传结束。
    if not tracks and detect_only:
        tracks = [{"position_lv1": params.get("position_lv1") or "__detect__",
                   "known_job_ids": []}]
    if not tracks and not detect_only:
        # 诊断:把节点实际收到的 params 键 + tracks 情况带进回报,一眼区分
        # "节点代码旧(读不到tracks字段)" 还是 "后端真下发了空tracks"。
        _keys = sorted((params or {}).keys())
        _raw_tracks = params.get("tracks")
        # 非 list 时不能报 len(字符串的 len 是字符数,会误导),直接贴原值前100字符
        _tinfo = (f"长度={len(_raw_tracks)}" if isinstance(_raw_tracks, list)
                  else f"值={repr(_raw_tracks)[:100]}")
        _report(client, base, node_id, task_id, False,
                f"拒绝采集:未指定分类。节点收到params键={_keys},"
                f"tracks类型={type(_raw_tracks).__name__},tracks{_tinfo}", 0)
        return

    import company_collect

    async def _push_one_track(pos: str, data: dict, plist: list) -> int:
        """把一个轨道的采集结果推送入库(ingest/company-jobs)。返回入库的岗位数。"""
        jb = (data or {}).get("jobs") or []
        cm = bool((data or {}).get("complete", False))
        et = int((data or {}).get("expected_total", 0) or 0)
        if not jb and not (cm and et == 0):
            print(f"[任务#{task_id}] 轨道 {pos}:无岗位,跳过入库")
            return 0
        payload = {"brand_id": brand_id,
                   "brand_name": data.get("brand_name", params.get("brand_name", "")),
                   "position_lv1": pos, "jobs": jb,
                   "position_list": plist, "complete": cm, "expected_total": et}
        resp = client.post(base + "/api/ingest/company-jobs",
                          json=payload, headers=_headers(node_id))
        resp.raise_for_status()
        r = resp.json()
        saved = int(r.get("saved", len(jb)) or 0)
        if not (r.get("success") and r.get("batch_id")):
            print(f"[任务#{task_id}] 轨道 {pos} 未被后端接受:{r.get('message','未知')}")
            return 0
        return saved

    print(f"[任务#{task_id}] 企业监控:brand={brand_id}"
          f" {'探测分类' if detect_only else f' {len(tracks)}个轨道'}")

    try:
        total_ingested = 0
        position_list = []   # BOSS分类全局,第一轨就全,只存一次
        bname = params.get("brand_name") or ""
        track_msgs = []
        data = {}   # 外层兜底,防 finally 引用未绑定

        for i, tr in enumerate(tracks):
            pos = (tr.get("position_lv1") or "").strip()
            known = tr.get("known_job_ids") or []
            if not pos:
                continue
            # 轨道间冷却:非首轨时歇 55~100s,模拟真人隔一段时间看一种分类
            if i > 0:
                wait = _random.uniform(55, 100)
                print(f"[任务#{task_id}] 轨道 #{i+1}/{len(tracks)} 间冷却 {wait:.0f}s...")
                # 冷却期间每10s调一次进度钩子,防止心跳线程误判离线
                for _ in range(int(wait // 10)):
                    await _asyncio.sleep(10)
                    company_collect._progress()
                await _asyncio.sleep(wait % 10)

            print(f"[任务#{task_id}] 轨道 #{i+1}/{len(tracks)} pos={pos} 开始")
            data = await company_collect.collect_brand(
                brand_id, pos, detect_only=detect_only,
                collect_jd=collect_jd, known_job_ids=known,
                remote=base, ingest_key=settings.ingest_key)

            if (data or {}).get("login_required"):
                _report(client, base, node_id, task_id, False,
                        "[未登录] BOSS企业号(9223)未登录,已跳过本任务,请扫码登录", 0)
                return

            # 探测分类:只拿第一轨即回传(所有轨道分类相同,拿一轨够)
            if detect_only:
                pl = (data or {}).get("position_list") or []
                if not data.get("page_loaded"):
                    _report(client, base, node_id, task_id, False,
                            "未探到分类(可能风控或brandId失效)", 0)
                    return
                client.post(base + "/api/ingest/company-positions",
                           json={"brand_id": brand_id, "position_list": pl,
                                 "brand_name": data.get("brand_name", ""),
                                 # 完整分类 code(含 count=0):后端对账用它区分
                                 # "分类真被删"和"临时没岗位",避免误删监控轨道。
                                 "all_position_codes": data.get("all_position_codes", []) if data else []},
                           headers=_headers(node_id)).raise_for_status()
                msg = f"探测分类完成:{len(pl)} 个真实分类" if pl \
                      else "探测完成:该公司无细分分类"
                _report(client, base, node_id, task_id, True, msg, len(pl))
                print(f"[任务#{task_id}] {msg}。")
                return

            if not position_list:
                position_list = (data or {}).get("position_list") or []
                bname = data.get("brand_name") or bname

            saved = await _push_one_track(pos, data, position_list)
            total_ingested += saved
            track_msgs.append(f"  {pos}:{saved}岗")

        # 全部轨道采完,统一汇报
        bname = data.get("brand_name", bname) if data else bname
        summary = f"{brand_id}({bname}):{len(tracks)}轨道,共{total_ingested}岗"
        if len(tracks) > 1:
            summary += "\n" + "\n".join(track_msgs)
        _report(client, base, node_id, task_id, True, summary, total_ingested)
        print(f"[任务#{task_id}] 完成:{total_ingested}岗。")
    except Exception as e:
        msg = f"企业监控异常:{e}"
        print(f"[任务#{task_id}] {msg}")
        _report(client, base, node_id, task_id, False, msg, 0)


def _run_ocr_task(client: httpx.Client, base: str, node_id: str, task: dict) -> None:
    """OCR 任务:逐人下载 PDF -> POST 本地 OCR 服务 -> 回传识别结果。

    一次任务含多人(params.person_ids),逐人处理,最后统一回报。兼容旧单 person_id 格式。
    """
    task_id = task["id"]
    params = task.get("params") or {}
    # 新格式:person_ids 数组;旧格式:单个 person_id。兼容两种。
    person_ids = params.get("person_ids") or []
    if not person_ids and params.get("person_id"):
        person_ids = [int(params.get("person_id", 0))]
    if not person_ids:
        _report(client, base, node_id, task_id, False, "ocr任务缺person_id", 0)
        return
    done = failed = 0
    msgs = []
    for pid in person_ids:
        pid = int(pid or 0)
        if not pid:
            continue
        print(f"[任务#{task_id}] OCR {done+failed+1}/{len(person_ids)}:person={pid}")
        try:
            pdf_url = f"{base}/api/ingest/resume-pdf/{pid}"
            r = client.get(pdf_url, headers=_headers(node_id))
            r.raise_for_status()
            pdf_bytes = r.content
            ocr_url = settings.ocr_service_url.rstrip("/") + "/ocr"
            files = {"file": ("resume.pdf", pdf_bytes, "application/pdf")}
            with httpx.Client(timeout=600) as ocr_client:
                resp = ocr_client.post(ocr_url, files=files)
            resp.raise_for_status()
            data = resp.json()
            result_payload = {
                "person_id": pid,
                "layer": (data.get("layer") or ""),
                "paddle": (data.get("paddle") or ""),
                "merged": (data.get("merged") or data.get("text") or ""),
                "flag": (data.get("flag") or ""),
            }
            rr = client.post(base + "/api/ingest/ocr-result",
                             json=result_payload, headers=_headers(node_id))
            rr.raise_for_status()
            merged_len = len(result_payload["merged"])
            if merged_len > 0:
                done += 1
                msgs.append(f"  person={pid}:{merged_len}字")
            else:
                failed += 1
                msgs.append(f"  person={pid}:无文字")
        except Exception as e:
            failed += 1
            msgs.append(f"  person={pid}:异常({e})")
    total = done + failed
    ok = done > 0 or (total == 0)
    summary = f"OCR完成:{total}人(成功{done}/失败{failed})"
    if total <= 10:
        summary += "\n" + "\n".join(msgs)
    _report(client, base, node_id, task_id, ok, summary, done)
    print(f"[任务#{task_id}] {summary}")


async def _run_search_task(client: httpx.Client, base: str, node_id: str, task: dict) -> None:
    """执行一条采集任务:采集 -> 入库 -> 回报。异常兜底回报 failed。"""
    task_id = task["id"]
    keyword = task.get("keyword") or ""
    params = task.get("params") or {}
    pages = max(1, min(10, int(params.get("pages", 3))))
    # 目标净人数:结果驱动主参数(硬上限 100)。缺省 0 时退回旧固定翻页(兼容旧任务)。
    target_count = max(0, min(100, int(params.get("target_count", 0) or 0)))
    auto_detail = bool(params.get("auto_detail", True))
    # 不限职位:默认开(搜全量),定向搜某职位类别时前端可关。缺省视为开。
    unlimited_job = bool(params.get("unlimited_job", True))
    # 筛选条件:任务里存的是原始选项文字(9 个维度,与 filters.FILTER_GROUPS 对齐),
    # 这里交给 normalize_conditions 校验成合法子集(非法/未知一律丢弃)。
    _FILTER_KEYS = ("degree", "school", "experience", "age", "gender",
                    "active", "job_hop", "apply_status", "job_require")
    raw = {k: params.get(k) for k in _FILTER_KEYS}
    raw = {k: v for k, v in raw.items() if v}
    conditions = normalize_conditions(raw) if raw else {}

    # 【已封死】候选人线全程无 Runtime,不再有旧版回退。
    # 曾经这里有 safe_mode 开关,任务下发 safe_mode:false 就回退到用 Runtime.evaluate
    # 的旧 CdpSession——那是掉号后门(见记忆 runtime-enable-detected)。现已删除旧路径,
    # 无论任务传什么都只走 search_collect_safe(无 Runtime)。保留变量仅为兼容日志。
    safe_mode = True
    print(f"[任务#{task_id}] 开始:关键词={keyword} 翻页={pages} "
          f"不限职位={unlimited_job} 条件={conditions or '无'} 模式=SAFE(无Runtime)")
    # 【本机单实例锁】同一时刻只允许一个采集进程操作 9222,防两进程互相打架触发风控
    from crawler.instance_lock import InstanceLock
    lock = InstanceLock()
    if not lock.acquire():
        msg = "本机已有采集进程在操作浏览器(9222),本任务跳过以免互相干扰"
        print(f"[任务#{task_id}] {msg}")
        _report(client, base, node_id, task_id, False, msg, 0)
        return
    try:
        if not await crawler.check_browser():
            msg = "未检测到浏览器(9222),请先跑 start_browser.py 并登录 BOSS"
            print(f"[任务#{task_id}] {msg}")
            _report(client, base, node_id, task_id, False, msg, 0)
            return
        # 【未登录跳过】浏览器活着但招聘号(9222)没登录(被弹到登录页)。只跳过当前这条,
        # 回报固定前缀 message,后端据此去重发飞书告警(30分钟一次)。纯读标签页URL,不导航。
        if not await crawler.check_login():
            msg = "[未登录] BOSS招聘号(9222)未登录,已跳过本任务,请扫码登录"
            print(f"[任务#{task_id}] {msg}")
            _report(client, base, node_id, task_id, False, msg, 0)
            return
        # 详情规划回调:详情阶段前,crawler 把列表抓到的 geek_id 交给它,查后端
        # seen_count 取样规则,拿回"该跳过的老人"。同步 httpx(在事件循环里跑一个
        # 短阻塞请求,可接受);失败返回空集,crawler 会退化为全点(不漏)。
        def _detail_plan(geek_ids: list) -> list:
            if not geek_ids:
                return []
            try:
                r = client.post(base + "/api/collect/detail-plan",
                                json={"geek_ids": geek_ids},
                                headers=_headers(node_id))
                r.raise_for_status()
                data = r.json() or {}
                skip = data.get("skip_ids") or []
                print(f"[任务#{task_id}] 详情规划:{len(geek_ids)} 人,"
                      f"跳过已采老人 {len(skip)},待点 {data.get('take_count', 0)}")
                return skip
            except Exception as e:
                print(f"[任务#{task_id}] 详情规划失败(退化为全点):{e}")
                return []

        # 跨任务去重回调:采集前拉"库里该关键词已存在 geek_id",节点看到已存在的直接跳过。
        # 解决"同筛选反复采出同一批人"。失败返回空集(退化为不去重,不阻断)。
        def _known_ids(kw: str) -> list:
            try:
                r = client.post(base + "/api/collect/known-ids",
                                json={"keyword": kw},
                                headers=_headers(node_id))
                r.raise_for_status()
                ids = (r.json() or {}).get("geek_ids") or []
                print(f"[任务#{task_id}] 跨任务去重:该词库里已有 {len(ids)} 人,采集时跳过")
                return ids
            except Exception as e:
                print(f"[任务#{task_id}] 拉已存在id失败(退化为不去重):{e}")
                return []

        # 遥控任务一律自动搜索(网页下发时人不在浏览器边上)。
        # 只有无 Runtime 一条路,旧的 search_collect(CdpSession+evaluate)已删。
        items, report = await crawler.search_collect_safe(
            keyword.strip(), conditions, pages,
            unlimited_job=unlimited_job, auto_detail=auto_detail,
            detail_plan=_detail_plan,
            target_count=target_count, known_ids_getter=_known_ids,
        )
        print(f"[任务#{task_id}] 采到 {len(items)} 人,报告:{report}")
        # 带上 task_id,后端据此把本批人登记到任务-候选人关联表(留痕采了谁)
        ingested = _push_candidates(client, base, node_id, keyword, items, task_id)
        # 【关键校验】开了"不限职位"却没点上时才报警(jobClicked=false);关掉时
        # jobClicked=null,本就没打算点,不报警。没点上会搜到一堆单一岗位,顶到最前。
        search_rpt = report.get("search") or {}
        job_flag = search_rpt.get("jobClicked")
        warn = "[警告]未点上『不限职位』,结果可能被限定在单一岗位! " \
            if job_flag is False else ""
        # 结果驱动摘要:净/脏/跳过已存在/停止原因,让任务结果一眼看清为什么停。
        stat = ""
        if report.get("target_count"):
            stat = (f"净{report.get('clean_cnt', 0)}/{report['target_count']} "
                    f"脏{report.get('dirty_cnt', 0)} 跳过已存在{report.get('skip_known', 0)}"
                    f" 因[{report.get('stop_reason', '')}] ")
        msg = f"{warn}采集完成:{stat}入库 {ingested};{report}"
        _report(client, base, node_id, task_id, True, msg, ingested)
        print(f"[任务#{task_id}] 完成,入库 {ingested}。{stat}")
    except Exception as e:
        msg = f"采集异常:{e}"
        print(f"[任务#{task_id}] {msg}")
        _report(client, base, node_id, task_id, False, msg, 0)
    finally:
        # 无论成功失败都释放单实例锁,下一条任务才能拿到
        lock.release()


def _claim(client: httpx.Client, base: str, node_id: str) -> dict | None:
    """领一条任务;无任务返回 None。网络错误打印后返回 None(下轮再试)。"""
    try:
        resp = client.get(base + "/api/collect/tasks/next", headers=_headers(node_id))
        resp.raise_for_status()
        return resp.json().get("task")
    except Exception as e:
        print(f"[轮询] 领任务失败:{e}")
        return None


# 主循环"存活上限":距 liveness 上次刷新超过它,视为主循环真卡死(Chrome崩溃后
# asyncio.run 永不返回、ws 永久 hang),心跳停止上报→节点自然转离线,不再"造假在线"。
# liveness 由两处刷新:①主循环每轮迭代顶部;②company 采集任务【每有进展就刷新】(进度钩子,
# 见 _run_task 注入)。所以长任务只要还在翻页/点岗位就一直保活,20 分钟只用来兜"某一步真
# hang 住"的死局(此时既不推进采集也不回主循环)。节点侧 20min 死判 + 云端"节点掉线才判死
# 采集任务"(见 crud.heal_orphan_collect)两层配合:正常采集永不被误杀,真卡死才放行。
_LIVENESS_MAX_SILENCE = 20 * 60


def _start_heartbeat(base: str, node_id: str, stop: threading.Event,
                     liveness: dict, interval: float = 45.0) -> threading.Thread:
    """独立心跳线程:不管主循环在领任务还是在跑【长任务】,都定时打心跳保持在线。

    【为什么必须独立线程】主循环执行一条企业采集任务可能十几分钟(取JD后更长:翻页
    40~90s×多页 + 逐张点卡片),这期间不轮询 tasks/next、不刷 last_seen。而在线窗口
    只有 150s,于是【正在忙的健康节点被误判离线】——顶部灯灭,更糟的是调度 run_once
    的 count_online_company_nodes 归零,整轮直接跳过不下发。用户看到的"休眠时离线"就是
    这个:节点闷头跑长任务时心跳断了。独立线程用自己的 httpx.Client(不和主循环抢连接),
    间隔 45s 远小于 150s 窗口,长任务全程也稳在线。stop 事件一置位就干净退出。

    【不无条件造假】liveness["at"] 是主循环每轮迭代顶部更新的存活时间戳。若主循环真卡死
    (超过 _LIVENESS_MAX_SILENCE 没喂),心跳【停止上报】,让节点自然离线——否则会掩盖
    "节点在线却无产出"这个排障信号(见 review 发现#3)。正常长任务仍在上限内,不受影响。
    """
    def _beat():
        # 心跳线程自带 client,超时给短些:心跳失败不该拖住线程,下一拍再打即可。
        with httpx.Client(timeout=15) as hb:
            while not stop.is_set():
                # 主循环长时间没喂时间戳 = 真卡死,停发心跳让节点离线(不造假)
                last = liveness.get("at") or 0.0
                if time.monotonic() - last <= _LIVENESS_MAX_SILENCE:
                    try:
                        hb.post(base + "/api/collect/heartbeat",
                                json={"node_id": node_id, "hostname": _hostname(),
                                      "caps": settings.caps_str},
                                headers={"X-Ingest-Key": settings.ingest_key})
                    except Exception:
                        pass  # 心跳失败静默(网络抖动),不刷屏、不中断;下一拍继续
                # 用 stop.wait 而非 sleep:停止时立即唤醒退出,不等满一个 interval
                stop.wait(interval)

    t = threading.Thread(target=_beat, name="heartbeat", daemon=True)
    t.start()
    return t


def main(argv=None, *, node_id_override=None, capabilities=None, refresh_settings=None) -> None:
    p = argparse.ArgumentParser(description="本地采集守护(轮询云端任务队列)")
    p.add_argument("--interval", type=int, default=15, help="轮询间隔秒数(默认15)")
    p.add_argument("--once", action="store_true", help="只领一条任务干完就退(调试)")
    args = p.parse_args(argv)

    base = _base_url()
    interval = max(5, args.interval)  # 别太密,给云端喘息
    # 任务级冷却:碰 BOSS 的任务(company/search)完成后,强制歇一段随机时间再领下一条。
    # 【风控命门】多分类采集会一次入队多条任务,若背靠背连采(页间虽有停顿但任务间没有),
    # 从 BOSS 视角就是持续高强度访问,极易触发风控。这里让任务之间有真人级的长间隔。
    # OCR 不碰 BOSS,不受此冷却约束。
    # 【风控命门·勿改小】任务间冷却必须 90~180s。改小(如20~45s)会让多分类连采从
    # BOSS 视角变成持续高强度访问,直接触发风控掉号(见项目记忆 task-level-cooldown)。
    COOLDOWN_LO, COOLDOWN_HI = 90.0, 180.0
    print(f"[守护] 云端={base} 轮询间隔={interval}s 任务间冷却={COOLDOWN_LO:.0f}~{COOLDOWN_HI:.0f}s")
    print("[守护] 前提:已跑 start_browser.py 登录 BOSS。Ctrl+C 停止。")

    # 守护启动时从磁盘重读一次能力:菜单里切换能力只写磁盘,settings 单例是 exe
    # 启动那刻定格的,若不重读,守护会用旧 caps 上报云端(前端按 caps 筛节点会漏)。
    from crawler import node_state
    settings.node_caps = list(capabilities if capabilities is not None else node_state.get_caps())
    print(f"[守护] 本机能力={settings.caps_str or '(无)'}")

    with httpx.Client(timeout=650) as client:  # 采集可能几分钟,超时给足
        # 先确保拿到节点 id(本地没有就向云端要一个,落盘复用)
        node_id = node_id_override or _ensure_node_id(client, base)
        print(f"[守护] 节点={node_id}")
        # 独立心跳线程:长任务执行期间主循环不轮询,靠它定时打心跳保持在线(见函数注释)。
        # --once 也起:用 --once 跑一条真实企业采集也可能十几分钟,同样需要保活;
        # finally 里会停掉,无副作用。
        hb_stop = threading.Event()
        liveness = {"at": time.monotonic()}
        hb_thread = _start_heartbeat(base, node_id, hb_stop, liveness)
        try:
            while True:
                liveness["at"] = time.monotonic()
                if refresh_settings is not None:
                    refresh_settings(settings)
                task = _claim(client, base, node_id)
                if task:
                    # 任务执行期间防止系统息屏/睡眠——纯系统电源API,不碰浏览器/网络,
                    # 跟 BOSS 风控无关。睡眠会挂起 Chrome 导致采集中断,任务间冷却期
                    # 不需要防(那段就该让机器正常休息),只包住"真正在跑"这一段。
                    keep_awake.prevent_sleep()
                    try:
                        # 传 liveness:company 采集会注入进度钩子,跑长任务时靠采集进展持续保活
                        mode = asyncio.run(
                            _run_task(client, base, node_id, task, liveness))
                    finally:
                        keep_awake.allow_sleep()
                    if args.once:
                        return
                    # 碰 BOSS 的任务(company/search)完成后强制长冷却,绝不背靠背连采。
                    # 多分类采集靠这段间隔把"连续 N 轮翻页"摊成"每轮之间歇 1~3 分钟"。
                    if mode in ("company", "search"):
                        cd = random.uniform(COOLDOWN_LO, COOLDOWN_HI)
                        print(f"[守护] 任务完成,冷却 {cd:.0f}s 再领下一条(防风控,勿关)。")
                        time.sleep(cd)
                    continue  # 冷却后再领,可能还有排队任务
                if args.once:
                    print("[守护] 当前无任务(--once 模式),退出。")
                    return
                time.sleep(interval)
        finally:
            # 退出(Ctrl+C/异常)时停掉心跳线程,不留悬挂线程
            hb_stop.set()
            if hb_thread:
                hb_thread.join(timeout=2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[守护] 已停止。")
    except Exception as e:
        print(f"[错误] {e}")
        sys.exit(1)
