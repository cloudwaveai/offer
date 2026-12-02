"""FastAPI 入口:用户登录、浏览器控制、爬取收集、候选人查询、简历库"""
import json
import hashlib
import os
import uuid

from fastapi import (
    BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Request, Query,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db, init_db, SessionLocal
from . import auth, crud, crypto, schemas

app = FastAPI(title="BOSS 招聘候选人筛选", version="0.1.0",
              docs_url=None, redoc_url=None, openapi_url=None)

# 允许前端 dev server 跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def _startup():
    init_db()  # 自动建库建表
    # 启动清理必须早于归纳/泄密 worker 恢复：先删历史脏候选、修正一人一归纳状态，
    # 再让 pending 按 person_id 唯一恢复，避免旧脏任务重新调用外部服务。
    from . import startup_cleanup
    cleanup_result = startup_cleanup.run_startup_cleanup()
    print(f"[startup-cleanup] {json.dumps(cleanup_result, ensure_ascii=False)}")
    # 首次启动时使用环境配置创建管理员。
    db = SessionLocal()
    try:
        crud.ensure_default_admin(db)
    finally:
        db.close()
    # OCR 已下放本地 OCR 节点(collect_task mode=ocr,节点轮询领取),
    # 云端不再起本进程 OCR worker。ocr_queue 模块保留(未引用)以防回滚。
    # 起 AI 归纳 10 并发 worker,恢复上次没跑完的(pending)——耗时主要是外部 HTTP 等待。
    from . import summary_queue
    workers = summary_queue.start_worker()
    summary_queue.recover_pending()
    print(f"[summary] 已启动 {workers} 个并发 worker")
    # 起泄密校验串行 worker,恢复上次没跑完的(pending)
    from . import leak_queue
    leak_queue.start_worker()
    leak_queue.recover_pending()
    # 启动即自愈:服务(重)启后,上次遗留的 running 孤儿必然是死的(没有节点在向刚起的
    # 进程回传),queued/pending 里没有活任务的也是僵尸。立刻全放行,根治"重启导致 OCR 卡死"。
    # max_running_minutes=0:不等超时,进程刚起就把所有残留 running 判死。
    db = SessionLocal()
    try:
        res = crud.heal_orphan_ocr(db, max_running_minutes=0)
        if res.get("expired") or res.get("revived"):
            print(f"[startup] OCR 自愈:清孤儿 {res['expired']},回滚僵尸 {res['revived']}")
        # 采集任务同样自愈:进程刚起,残留 running 必是上次遗留的死任务,立即全清(max=0)
        healed = crud.heal_orphan_collect(db, max_running_minutes=0)
        if healed:
            print(f"[startup] 采集自愈:清死任务 {healed} 条")
    except Exception as e:
        print(f"[startup] 自愈失败:{e}")
    finally:
        db.close()
    # 起企业监控自动采集调度器(按库里配置到点遍历关注列表下发采集任务)。
    # 总开关默认关闭,用户在前端「自动采集」页开启并配频率。
    from . import company_scheduler
    company_scheduler.start()
    # 起候选人 search 线定时采集调度器(遍历启用的搜索方案下发 search 任务)。
    # 独立 APScheduler 实例,总开关默认关闭,用户在「候选人采集」页开启并配频率。
    from . import search_scheduler
    search_scheduler.start()


@app.on_event("shutdown")
async def _shutdown():
    """正常停服时通知归纳 worker 退出；在途 HTTP 由 daemon 线程负责异常退出兜底。"""
    from . import summary_queue
    summary_queue.stop_workers()
    from . import company_scheduler, search_scheduler, leak_queue
    company_scheduler.stop()
    search_scheduler.stop()
    await leak_queue.stop_worker()


def current_user(authorization: str = Header(default="")) -> str:
    """鉴权依赖:从 Authorization: Bearer <token> 解析用户名,失败 401"""
    token = authorization.removeprefix("Bearer ").strip()
    username = auth.verify_token(token)
    if not username:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return username


def verify_ingest_key(x_ingest_key: str = Header(default="")) -> bool:
    """采集推送鉴权:比对共享密钥(X-Ingest-Key)。用 compare_digest 防时序攻击。

    未配置 ingest_key(空)时一律拒绝,避免误开放公网入口。
    """
    import hmac
    expected = settings.ingest_key or ""
    if not expected or not hmac.compare_digest(x_ingest_key or "", expected):
        raise HTTPException(status_code=401, detail="采集密钥无效")
    return True


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.post("/api/ingest/candidates", response_model=schemas.IngestResp)
def ingest_candidates(
    req: schemas.IngestReq,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """接收本地采集器推送的候选人数据,入库(去重 + 脏数据丢弃在 upsert 内做)。

    公网侧数据入口:本地采集器采完 geeks.json 后 POST 到这里。用共享密钥鉴权,
    不需要用户登录 token(采集器是机器对机器)。
    """
    items = req.items or []
    if not items:
        return schemas.IngestResp(success=True, message="空数据,未入库", ingested=0)
    # 给没带 keyword 标签的补上本批关键词(和在线采集入库口径一致)
    kw = (req.keyword or "").strip()
    if kw:
        for it in items:
            if not it.get("keyword"):
                it["keyword"] = kw
    # 脏数据丢弃不入库:dirty=被丢弃的脏数据数,kept=真正入库(净)的人 [{geek_id,name}]
    n, dirty, kept = crud.upsert_candidates(db, items)
    # 遥控任务采集会带 task_id:把本批【入库的净数据】登记到任务-候选人关联表(留痕采了谁)。
    # 用 kept 而非全部 items——脏数据已丢弃不入库,不能再登记进关联(否则"查看采集人"
    # 会列出查无此人的脏 geek_id)。老库已有的净人仍在 kept 里,照常留痕。
    if req.task_id and kept:
        crud.link_task_candidates(db, req.task_id, kept)
    msg = f"已入库 {n} 人" + (f",丢弃脏数据 {dirty} 人" if dirty else "")
    return schemas.IngestResp(success=True, message=msg, ingested=n, skipped=dirty)


# —— 采集遥控台 ——
# 节点在线状态:进程内存记最后一次领任务时间;节点每次轮询 next 或独立心跳刷新。
# 不落库,重启即清零(重启后节点下次轮询会立刻重新点亮)。
# 【语义】这是单一全局值,表达的是"至少有一个节点在线"(顶部指示灯用),不区分是哪个
# 节点——任一节点轮询/心跳都会刷新它。要看【每个节点】各自在线与否,用 /api/collect/nodes
# (按 node.last_seen 逐个判)。多节点部署时顶部灯亮只代表"至少一个在线",别当单节点状态读。
_node_last_seen: dict = {"at": None, "node_id": ""}
# 与 crud.NODE_ONLINE_WINDOW 统一(150s):节点采完有 45~90s 冷却期不轮询,窗口太小会把
# 正在冷却的健康节点误判离线,导致顶部指示灯和节点列表两处状态打架。
from .crud import NODE_ONLINE_WINDOW as _NODE_ONLINE_WINDOW


@app.post("/api/collect/tasks", response_model=schemas.CollectTaskOut)
def create_collect_task(
    req: schemas.CollectTaskCreate,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """网页下发采集任务。search 模式存 9 个筛选维度;company 模式存企业监控参数。
    target_node 指定派给哪个节点(空=任意有能力的节点领)。"""
    from . import company_crud
    mode = (req.mode or "search").strip()
    if settings.collector_embedded_browser and mode == 'ocr':
        raise HTTPException(400, 'OCR 已停用，请在人员页使用 AI 总结')
    if mode == "company":
        # 企业监控任务:params 存 brand_id/brand_name + 分类信息,节点据此采企业岗位
        if not req.brand_id:
            raise HTTPException(status_code=400, detail="company 任务缺 brand_id")
        brand_id = req.brand_id.strip()
        pos_list = [p.strip() for p in (req.position_lv1_list or []) if p.strip()]
        if pos_list:
            # 多分类:一次下发=一条任务,tracks 数组打包全部勾选分类,节点侧内部逐个循环采
            # (跟 company_schedule.py 自动调度用同一套 tracks 结构、同一套节点侧执行逻辑)。
            # 同一企业已有未结束的 company 任务就拒绝,避免重复下发/连点炸出多条任务。
            if crud.has_active_company_task(db, brand_id):
                raise HTTPException(
                    status_code=409, detail="该企业已有一条采集任务正在进行,请等它完成再采。")
            params = {
                "brand_id": brand_id,
                "brand_name": req.brand_name or "",
                "detect_only": False,
                "tracks": [{"position_lv1": p,
                           "known_job_ids": company_crud.jd_job_ids(db, brand_id, p)}
                          for p in pos_list],
            }
        else:
            # 【旧】单分类路径,兼容探测分类等场景。两种合法 position_lv1:
            #  - 具体分类 code(如 160000 销售):正常按分类采
            #  - 哨兵 "__ALL__":仅【无细分分类的公司】用,采该公司全部在招岗位(整体一条轨道)
            pos = (req.position_lv1 or "").strip()
            if not req.detect_only and not pos:
                raise HTTPException(
                    status_code=400,
                    detail="采集必须指定分类(position_lv1),不支持采「全部」。请先探测分类并勾选后按分类采。")
            params = {
                "brand_id": brand_id,
                "position_lv1": req.position_lv1 or "",
                "brand_name": req.brand_name or "",
                "detect_only": bool(req.detect_only),  # 探测分类:轻量只拿分类
            }
        # 取不取JD不在这里控制:节点侧"非探测一律取JD",具体点哪些岗位由采集时逐页上报
        # 云端校验(库里有该岗位详情就跳过)决定。这里不再塞 collect_jd/known_job_ids。
    else:
        params = {
            # 目标净人数:结果驱动主参数(硬上限 100 防失控)。保留 pages 兼容旧节点。
            "target_count": max(1, min(100, req.target_count)),
            "pages": max(1, min(10, req.pages)),   # 硬上限 10,和本地口径一致
            "auto_detail": bool(req.auto_detail),
            "unlimited_job": bool(req.unlimited_job),  # 默认开,搜全量;关掉则定向搜某职位类别
            "degree": req.degree or None,
            "school": req.school or None,          # 多选,list
            "experience": req.experience or None,
            "age": req.age or None,
            "gender": req.gender or None,
            "active": req.active or None,
            "job_hop": req.job_hop or None,
            "apply_status": req.apply_status or None,
            "job_require": req.job_require or None,
        }
    task = crud.create_collect_task(db, req.keyword, params,
                                    mode=mode, target_node=req.target_node or "")
    return schemas.CollectTaskOut(**crud.collect_task_to_out(task))


@app.get("/api/collect/tasks", response_model=schemas.CollectTaskListResp)
def list_collect_tasks(page: int = Query(1, ge=1), size: int = Query(200, ge=1, le=200),
                       mode: str = Query("", pattern="^(|search|company|ocr)$"),
                       status: str = Query("", pattern="^(|pending|running|done|failed)$"),
                       db: Session = Depends(get_db), user: str = Depends(current_user)):
    """列采集任务(网页轮询看进度/结果)。"""
    return crud.collect_task_page(db, page, size, mode, status)


@app.delete("/api/collect/tasks/{task_id}")
def delete_collect_task(task_id: int, db: Session = Depends(get_db),
                        user: str = Depends(current_user)):
    """删除/取消一条采集任务(网页操作,需登录)。

    只能删 pending/done/failed;running 中的节点正在跑,不给删(见 crud)。
    """
    ok = crud.delete_collect_task(db, task_id)
    if not ok:
        raise HTTPException(status_code=409, detail="任务执行中或不存在,无法删除")
    return {"success": True}


@app.post("/api/collect/tasks/{task_id}/cancel")
def cancel_collect_task(task_id: int, db: Session = Depends(get_db),
                        user: str = Depends(current_user)):
    """手动终止一条 running 采集任务(网页操作,需登录)。

    把卡在"采集中"的死任务强制判 failed 放行。节点即使还活着,下次回报会被温和忽略
    (见 report_task_result),不会重复入库。终止后前端可再走"删除"清掉。
    """
    ok = crud.cancel_collect_task(db, task_id)
    if not ok:
        raise HTTPException(status_code=409, detail="任务不在执行中或不存在,无法终止")
    return {"success": True}


@app.get("/api/collect/status", response_model=schemas.NodeStatusResp)
def collect_node_status(user: str = Depends(current_user)):
    """采集节点在线状态(网页顶部指示灯)。"""
    from datetime import datetime, timedelta
    at = _node_last_seen["at"]
    online = bool(at and datetime.now() - at < timedelta(seconds=_NODE_ONLINE_WINDOW))
    return schemas.NodeStatusResp(online=online, last_seen=at)


@app.get("/api/collect/nodes", response_model=schemas.CollectNodeListResp)
def collect_nodes(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """列出所有采集节点及在线状态(多节点管理:网页派任务时选节点用)。"""
    nodes = crud.list_nodes(db)
    items = [schemas.CollectNodeOut(
        node_id=n.node_id, hostname=n.hostname, caps=n.caps or "recruit",
        note=n.note, online=crud.node_is_online(n), last_seen=n.last_seen,
    ) for n in nodes]
    return schemas.CollectNodeListResp(items=items)


@app.post("/api/collect/heartbeat", response_model=schemas.HeartbeatResp)
def collect_heartbeat(
    req: schemas.HeartbeatReq,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """节点心跳上报(密钥鉴权,机器对机器)。节点常驻时定时打,云端据此判在线。

    req.node_id 为空 = 节点首次连接:云端生成唯一 id 建节点,响应把 id 带回,
    节点落盘复用。有 id 的照常刷新在线时间。
    """
    node = crud.heartbeat_node(db, req.node_id, req.hostname, req.caps)
    # 同时刷新进程内存的"最后在线"(顶部指示灯读它):节点跑长任务时不轮询 tasks/next,
    # 全靠独立心跳线程打这个接口保活;若这里不刷内存,顶部灯在长任务期间仍会误灭。
    from datetime import datetime
    _node_last_seen["at"] = datetime.now()
    if req.node_id:
        _node_last_seen["node_id"] = req.node_id
    return schemas.HeartbeatResp(success=True, node_id=node.node_id)


@app.get("/api/collect/tasks/next", response_model=schemas.ClaimResp)
def claim_next_task(
    x_node_id: str = Header(default=""),
    x_node_caps: str = Header(default=""),
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """节点领任务(密钥鉴权,机器对机器)。同时刷新在线时间。

    无待办任务返回 {task: null},节点据此 sleep 后再轮询。
    """
    from datetime import datetime
    _node_last_seen["at"] = datetime.now()
    _node_last_seen["node_id"] = x_node_id or ""
    # 领任务时也顺带刷新节点心跳(节点未必单独打心跳,轮询即视为在线)。
    # hostname 传空:不用 node_id 覆盖已有主机名——真实主机名由独立心跳线程上报,
    # 若这里拿 node_id 当 hostname 写库,会和心跳交替覆盖,前端节点列表主机名列抖动。
    if x_node_id:
        crud.heartbeat_node(db, x_node_id, "", x_node_caps or "recruit")
    # 自动兜底:清掉卡死的 OCR 孤儿任务(节点重启后卡在 running 永不回传的)。
    # 放在领任务时机上,不用额外定时器;超时的判 failed、人员回滚"待识别"重新排。
    # best-effort:清理异常绝不能挡住正常领任务,吞掉。
    try:
        stale_ocr = crud.expire_stale_ocr_tasks(db)
        for pid in stale_ocr:
            p = crud.get_person(db, pid)
            if p and (p.resume_status or "") in ("queued", "pending"):
                crud.set_resume_status(db, p, "uploaded")
    except Exception:
        db.rollback()
    # 采集任务运行时自愈:判据=【持有节点是否掉线】(不再固定15分钟墙上时钟,免误杀正在
    # 正常采集的长任务)。节点在线就放过,掉线/无node_id/超兜底上限才判死。挂在领任务时机,
    # 不加定时器;best-effort,清理异常不挡领任务。
    try:
        healed = crud.heal_orphan_collect(db)
        if healed:
            print(f"[claim] 采集自愈:清死任务 {healed} 条")
    except Exception:
        db.rollback()
    task = crud.claim_next_task(db, x_node_id)
    if not task:
        return schemas.ClaimResp(task=None)
    return schemas.ClaimResp(task=schemas.CollectTaskOut(**crud.collect_task_to_out(task)))


# 未登录告警去重:{node_id: 上次告警的 monotonic 时间}。进程内内存,重启清零(可接受)。
# 同一节点未登录时,后面每条任务都会回报未登录,靠这个窗口把飞书告警压到 30 分钟一次。
_LOGIN_ALERT_TS: dict[str, float] = {}
_LOGIN_ALERT_WINDOW_SEC = 30 * 60   # 同节点 30 分钟内只告警一次


def _alert_login_once(node_id: str, message: str) -> None:
    """节点回报未登录时发飞书告警,同节点 30 分钟去重。失败吞异常,绝不影响回报主流程。"""
    import time
    key = node_id or "unknown"
    now = time.monotonic()
    last = _LOGIN_ALERT_TS.get(key, 0.0)
    if now - last < _LOGIN_ALERT_WINDOW_SEC:
        return   # 窗口内已告警过,静默(防刷屏)
    _LOGIN_ALERT_TS[key] = now
    try:
        from . import feishu_bot
        feishu_bot.broadcast_to_all_chats(
            f"**采集节点未登录**\n\n节点 `{key}` 回报:{message}\n\n"
            f"采集任务已跳过。请到该节点机器上扫码登录 BOSS 后即可恢复采集。",
            title="采集节点未登录告警", template="red")
    except Exception:
        pass   # 告警发送失败不影响任务回报


@app.post("/api/collect/tasks/{task_id}/result", response_model=schemas.CollectTaskOut)
def report_task_result(
    task_id: int,
    req: schemas.TaskResultReq,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """节点回报任务结果(密钥鉴权)。置 done/failed。

    若任务已被手动终止/超时自愈(不再是 running),finish 返回 None:这是死任务的
    迟到回报,不再翻转状态,温和忽略(200 + accepted=False),不抛 404 吓到节点。
    真正查不到的任务另行 404。
    """
    from .models import CollectTask
    # 【未登录告警】节点回报是所有任务(定时+手动)的唯一入口,在这里集中判"未登录"并去重告警。
    # message 带固定前缀 "[未登录]"(见 collector/agent.py 两条线的跳过回报)。
    if not req.success and "[未登录]" in (req.message or ""):
        _alert_login_once(req.node_id or "", req.message or "")
    exists = db.query(CollectTask).filter(CollectTask.id == task_id).first()
    task = crud.finish_collect_task(
        db, task_id, req.success, req.message, req.ingested, req.node_id)
    if not task:
        if not exists:
            raise HTTPException(status_code=404, detail="任务不存在")
        # 任务存在但已结束(被终止/自愈),忽略这次迟到回报
        return schemas.CollectTaskOut(**crud.collect_task_to_out(exists))
    return schemas.CollectTaskOut(**crud.collect_task_to_out(task))


@app.post("/api/collect/detail-plan", response_model=schemas.DetailPlanResp)
def plan_detail(
    req: schemas.DetailPlanReq,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """节点详情阶段前的取样规划(密钥鉴权,机器对机器)。

    节点上报本任务列表抓到的全部 geek_id,后端按 seen_count 取样规则算出"该跳过的
    老人"(已有详情且没到复取点)返回。节点据此点前跳过,省点击、护账号;新人和无
    详情的人一律要点,不漏数据。规划失败时节点会退化为全点,所以这里出错不致命。"""
    skip, take = crud.plan_detail_targets(db, req.geek_ids or [])
    return schemas.DetailPlanResp(skip_ids=skip, take_count=take)


@app.post("/api/collect/known-ids", response_model=schemas.KnownIdsResp)
def known_ids(
    req: schemas.KnownIdsReq,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """节点采集前拉【已存在 geek_id】做跨任务去重(密钥鉴权,机器对机器)。

    节点缓存返回的集合,采集时看到已存在的 id 直接跳过——解决"同筛选反复采同一批人"。
    keyword 给了只返回该关键词下已采的;失败节点会退化为不去重(不阻断采集)。"""
    ids = crud.list_known_geek_ids(db, (req.keyword or "").strip() or None)
    return schemas.KnownIdsResp(geek_ids=ids)


@app.post("/api/collect/company/page-jd-check",
          response_model=schemas.PageJdCheckResp)
def company_page_jd_check(
    req: schemas.PageJdCheckReq,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """企业采集【逐页 JD 校验】(密钥鉴权,机器对机器)。

    节点采完本页岗位列表,把本页 job_id 全上报;后端查 JD 表(CompanyJobJD),
    把【已有正文 或 已判空达阈值】的算 have(不用再点),其余算 need(需本页点开取)。
    节点只点 need,点完本页 need 全部拿到后再翻下一页——实现"一页校验齐了再翻页,不漏 JD"。

    基线是【JD 表状态】(company_crud.jd_job_ids),和整轮增量取JD同一套判据,自然收敛。"""
    from . import company_crud
    page_ids = [str(x) for x in (req.job_ids or []) if x]
    if not page_ids:
        return schemas.PageJdCheckResp(have_ids=[], need_ids=[])
    # 该轨道"不用再点"的全集(有正文 或 空探测达阈值),与本页取交集
    known = set(company_crud.jd_job_ids(db, req.brand_id, req.position_lv1 or ""))
    have, need = [], []
    for jid in page_ids:
        (have if jid in known else need).append(jid)
    return schemas.PageJdCheckResp(have_ids=have, need_ids=need)


@app.get("/api/collect/tasks/{task_id}/candidates",
         response_model=schemas.TaskCandidateListResp)
def list_collect_task_candidates(
    task_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """查看某条采集任务采到的候选人清单(网页任务列表点开看,需登录)。"""
    items = crud.list_task_candidates(db, task_id)
    return schemas.TaskCandidateListResp(
        task_id=task_id, total=len(items),
        items=[schemas.TaskCandidateOut(**it) for it in items])


@app.get("/api/collector/package")
def collector_package(user: str = Depends(current_user)):
    """下载采集节点【开箱即用 exe 包】zip。需登录。

    下发 collector/dist_pack:collector-node.exe(带运行时,双击即用)+ config.toml.example
    空模板 + 使用说明.md,不含密钥/登录态(见 collector_pack)。
    下载者解压 -> 填 config.toml -> 双击 exe 即可用。
    """
    from . import collector_pack
    try:
        data = collector_pack.build_zip_bytes()
    except FileNotFoundError:
        # dist_pack 缺失/为空:开发者还没在本机跑 build_exe.py 生成 exe
        raise HTTPException(status_code=500, detail="服务端未包含采集节点安装包")
    # 文件名用英文,避免中文名乱码;前端 blob 下载会用自己设的 collector-node.zip
    headers = {"Content-Disposition": "attachment; filename=collector-node.zip"}
    return Response(content=data, media_type="application/zip", headers=headers)


@app.post("/api/login", response_model=schemas.LoginResp)
def login(req: schemas.LoginRequest, db: Session = Depends(get_db)):
    """用户登录,返回签名 token"""
    user = crud.authenticate(db, req.username.strip(), req.password)
    if not user:
        return schemas.LoginResp(success=False, message="用户名或密码错误")
    token = auth.create_token(user.username)
    return schemas.LoginResp(success=True, message="登录成功", token=token, username=user.username)


# 采集动作(status/launch/collect/collect_search)已下放本地采集节点(collector/),
# 云端只经 /api/ingest/candidates 收数据入库、下面这些路由查看/管理数据。

@app.get("/api/candidates", response_model=schemas.CandidateListResp)
def candidates(
    keyword: str | None = None,
    degree: str | None = None,
    city: str | None = None,
    q: str | None = None,
    linked: bool | None = None,     # None 不限/True 仅已绑定简历库/False 仅未绑定
    has_detail: bool | None = None, # None 不限/True 仅有抓取详情/False 仅无详情
    geek_id: str | None = None,     # 精确定位单条(关联跳转用)
    page: int = 1,
    size: int = 20,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """分页查询已抓取的候选人(库里都是净数据,脏数据已丢弃不入库)"""
    total, items = crud.list_candidates(
        db, keyword, degree, city, q, page, size, geek_id, linked,
        has_detail)
    return schemas.CandidateListResp(total=total, items=items)


@app.delete("/api/candidates/without-detail",
            response_model=schemas.DeleteNoDetailResp)
def delete_candidates_without_detail(
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """批量删除没有抓取详情(detail_json 空)的候选人,连带清关联数据。
    详情才是深度价值数据,只有列表摘要的记录可一键清掉减噪。"""
    n = crud.delete_candidates_without_detail(db)
    return schemas.DeleteNoDetailResp(
        success=True, message=f"已删除 {n} 条无详情候选人", deleted=n)


@app.get("/api/candidates/{geek_id}/history", response_model=schemas.HistoryListResp)
def candidate_history(
    geek_id: str,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """查某候选人的关键字段变更历史(按时间倒序)。"""
    items = crud.list_candidate_history(db, geek_id)
    return schemas.HistoryListResp(items=items)


# —— 采集↔简历库 关联匹配 ——
# geek_id 不稳定、采集姓名脱敏,只能靠"内容指纹"列命中项 + 人工确认。见 match_candidate/match_rank。
# 不打分、不调 AI:命中项越多越像同一人,按命中数降序摆出来给人看。

@app.get("/api/match/for-person/{person_id}", response_model=schemas.MatchForPersonResp)
def match_for_person(
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """给某简历库人员,在采集库里列候选(命中项数量降序)。"""
    from . import match_rank, match_ai
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    # 禁用人员(测试账号等)不参与匹配,直接返回空,避免误关联
    if person.disabled:
        return schemas.MatchForPersonResp(items=[])
    ranked = match_rank.rank_candidates_for_person(db, person)
    # 打开对话框就把【已有的 AI 精判缓存】回填显示(只读,不调 AI):判过的直接看到
    # 历史档位,不必再点一次精判。没判过的 ai=None 显示空白。
    ranked = match_ai.attach_cached_for_person(db, person, ranked)
    linked = {l.geek_id for l in crud.list_links_by_person(db, person_id)}
    items = []
    for r in ranked:
        r["linked"] = r["geek_id"] in linked
        items.append(schemas.MatchCandidateItem(**r))
    return schemas.MatchForPersonResp(items=items)


@app.get("/api/match/for-candidate/{geek_id}", response_model=schemas.MatchForCandidateResp)
def match_for_candidate(
    geek_id: str,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """给某采集候选人,在简历库里列候选(命中项数量降序)。"""
    from . import match_rank, match_ai
    from .models import Candidate
    cand = db.query(Candidate).filter(Candidate.geek_id == geek_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail="候选人不存在")
    ranked = match_rank.rank_persons_for_candidate(db, cand)
    # 打开对话框就回填已有 AI 精判缓存(只读,不调 AI),已判过的直接显示历史档位。
    ranked = match_ai.attach_cached_for_candidate(db, cand, ranked)
    linked = {l.person_id for l in crud.list_links_by_geek(db, geek_id)}
    items = []
    for r in ranked:
        r["linked"] = r["person_id"] in linked
        items.append(schemas.MatchPersonItem(**r))
    return schemas.MatchForCandidateResp(items=items)


# —— AI 精判 ——
# 规则粗筛(上面两个接口)只保证同姓、按命中数排;这里对同一批候选再叫 AI 做语义判定,
# 回填档位/分/理由并重排。前端点「AI 精判」按钮才调,不打开就走,省 token。
@app.post("/api/match/ai-for-person/{person_id}", response_model=schemas.MatchForPersonResp)
def match_ai_for_person(
    person_id: int,
    force: bool = False,   # True=无视缓存强制重判(默认走缓存,画像没变直接读)
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """给简历库人员的同姓采集候选做 AI 精判(档位/分/理由 + 重排)。"""
    from . import match_rank, match_ai
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    if person.disabled:
        return schemas.MatchForPersonResp(items=[])
    ranked = match_rank.rank_candidates_for_person(db, person)
    try:
        ranked = match_ai.ai_judge_for_person(db, person, ranked, force=force)
    except match_ai.MatchAiError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    linked = {l.geek_id for l in crud.list_links_by_person(db, person_id)}
    items = []
    for r in ranked:
        r["linked"] = r["geek_id"] in linked
        items.append(schemas.MatchCandidateItem(**r))
    return schemas.MatchForPersonResp(items=items)


@app.post("/api/match/ai-for-candidate/{geek_id}", response_model=schemas.MatchForCandidateResp)
def match_ai_for_candidate(
    geek_id: str,
    force: bool = False,   # True=无视缓存强制重判(默认走缓存,画像没变直接读)
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """给采集候选人的同姓简历库候选做 AI 精判(档位/分/理由 + 重排)。"""
    from . import match_rank, match_ai
    from .models import Candidate
    cand = db.query(Candidate).filter(Candidate.geek_id == geek_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail="候选人不存在")
    ranked = match_rank.rank_persons_for_candidate(db, cand)
    try:
        ranked = match_ai.ai_judge_for_candidate(db, cand, ranked, force=force)
    except match_ai.MatchAiError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    linked = {l.person_id for l in crud.list_links_by_geek(db, geek_id)}
    items = []
    for r in ranked:
        r["linked"] = r["person_id"] in linked
        items.append(schemas.MatchPersonItem(**r))
    return schemas.MatchForCandidateResp(items=items)


# —— 比对视图 ——
# 点「查看」打开左右两栏对照:锚点吻合/矛盾一目了然 + 两边完整原文。只组装不判定。
@app.get("/api/match/compare", response_model=schemas.CompareResp)
def match_compare(
    geek_id: str,
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """给一对(采集候选人, 简历库人员)返回比对包。"""
    from . import match_compare as mcmp
    from .models import Candidate
    cand = db.query(Candidate).filter(Candidate.geek_id == geek_id).first()
    if not cand:
        raise HTTPException(status_code=404, detail="候选人不存在")
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    data = mcmp.build_compare(db, cand, person)
    data["left_name"] = cand.name or ""
    data["right_name"] = person.name or ""
    return schemas.CompareResp(**data)


@app.post("/api/match/link", response_model=schemas.LinkResp)
def match_link(
    req: schemas.LinkReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """确认一条采集↔简历库关联(人工点确认后落库)。

    绑定成功后自动触发泄密校验:建一条 pending 记录并入队,后台 worker 用 AI
    校验这个采集候选人的简历内容是否泄露了半糖去冰关键信息(优先详细内容)。
    """
    from .models import Candidate
    if not db.query(Candidate).filter(Candidate.geek_id == req.geek_id).first():
        raise HTTPException(status_code=404, detail="候选人不存在")
    if not crud.get_person(db, req.person_id):
        raise HTTPException(status_code=404, detail="人员不存在")
    crud.create_link(db, req.geek_id, req.person_id, 0, user)
    # 建校验记录 + 入队(记录先落库,worker 据此可恢复;入队失败不影响绑定)
    from . import leak_queue
    try:
        crud.upsert_leak_pending(db, req.geek_id, req.person_id)
        leak_queue.enqueue(req.geek_id, req.person_id)
    except Exception as e:
        db.rollback()
        return schemas.LinkResp(
            success=True, message=f"已关联，但泄密校验排队失败:{e}")
    return schemas.LinkResp(success=True, message="已关联,泄密校验已排队")


@app.delete("/api/match/link", response_model=schemas.LinkResp)
def match_unlink(
    req: schemas.LinkReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """解除一条关联(不动两边记录)。"""
    crud.delete_link(db, req.geek_id, req.person_id)
    return schemas.LinkResp(success=True, message="已解除关联")


# —— 泄密校验:查结果 / 手动重校验 ——

@app.get("/api/leak/check-by-person/{person_id}", response_model=schemas.LeakCheckListResp)
def leak_check_by_person(
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """查某人员所有关联的泄密校验结果(需登录)。一个人可能绑多个 geek_id 所以聚合。"""
    items = crud.list_leak_checks_by_person(db, person_id)
    return schemas.LeakCheckListResp(items=[schemas.LeakCheckOut(**it) for it in items])


@app.get("/api/leak/check", response_model=schemas.LeakCheckOut)
def get_leak_check(
    geek_id: str,
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """查某绑定对的泄密校验结果(需登录)。没有记录返回 pending 空壳。"""
    lc = crud.get_leak_check(db, geek_id, person_id)
    if not lc:
        return schemas.LeakCheckOut(geek_id=geek_id, person_id=person_id,
                                    status="none")
    return schemas.LeakCheckOut(**crud.leak_check_to_out(lc))


@app.post("/api/leak/recheck", response_model=schemas.LeakCheckOut)
def recheck_leak(
    req: schemas.LinkReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """手动重新校验一条绑定(重置为 pending 并重新入队)。"""
    from .models import Candidate
    if not db.query(Candidate).filter(Candidate.geek_id == req.geek_id).first():
        raise HTTPException(status_code=404, detail="候选人不存在")
    if not crud.get_person(db, req.person_id):
        raise HTTPException(status_code=404, detail="人员不存在")
    if not crud.get_link(db, req.geek_id, req.person_id):
        raise HTTPException(status_code=409, detail="关联关系已不存在，不能重新校验")
    from . import leak_queue
    lc = crud.upsert_leak_pending(db, req.geek_id, req.person_id)
    leak_queue.enqueue(req.geek_id, req.person_id)
    return schemas.LeakCheckOut(**crud.leak_check_to_out(lc))


# —— 查看已关联:不走匹配算法,直接按关系表查对面详情 ——
# (匹配弹窗靠 linked 标记认已绑,但对面资料一变可能不再命中而看不到,故单列)

@app.get("/api/match/linked-of-person/{person_id}", response_model=schemas.MatchForPersonResp)
def linked_of_person(
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """某简历库人员已关联的采集候选人清单(含采集侧详情)。"""
    from .models import Candidate
    items = []
    for l in crud.list_links_by_person(db, person_id):
        cand = db.query(Candidate).filter(Candidate.geek_id == l.geek_id).first()
        items.append(schemas.MatchCandidateItem(
            geek_id=l.geek_id,
            name=cand.name if cand else None,
            school=cand.school if cand else None,
            company=cand.company if cand else None,
            city=cand.city if cand else None,
            hits=[], linked=True,
        ))
    return schemas.MatchForPersonResp(items=items)


@app.get("/api/match/linked-of-candidate/{geek_id}", response_model=schemas.MatchForCandidateResp)
def linked_of_candidate(
    geek_id: str,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """某采集候选人已关联的简历库人员清单。"""
    items = []
    for l in crud.list_links_by_geek(db, geek_id):
        person = crud.get_person(db, l.person_id)
        items.append(schemas.MatchPersonItem(
            person_id=l.person_id,
            name=person.name if person else None,
            department=person.department if person else None,
            hits=[], linked=True,
        ))
    return schemas.MatchForCandidateResp(items=items)


# —— 简历库:飞书人员同步、上传简历、OCR ——

@app.post("/api/resume/sync", response_model=schemas.FeishuSyncResp)
def resume_sync(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """从飞书通讯录拉取全部人员,按 open_id 去重入库。"""
    from . import feishu
    try:
        persons = feishu.sync_users()
    except Exception as e:
        return schemas.FeishuSyncResp(success=False, message=f"飞书同步失败: {e}")
    if not persons:
        return schemas.FeishuSyncResp(success=True, message="未拉到人员,请检查应用通讯录权限", synced=0)
    r = crud.upsert_persons(db, persons)
    # 消息带上本次判定的离职/复职数,让人一眼看到通讯录变动(仅展示,不做处置)
    tail = ""
    if r["left"]:
        tail += f",新判定离职 {r['left']} 人"
    if r["back"]:
        tail += f",{r['back']} 人恢复在职"
    return schemas.FeishuSyncResp(success=True, message="同步成功" + tail,
                                  synced=r["synced"])


@app.post("/api/resume/sync-real-names", response_model=schemas.FeishuSyncResp)
def resume_sync_real_names(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """从飞书人事(CoreHR)补充法定姓名。增量:只补库里还没有真名的在职飞书员工。

    与通讯录同步分开:两者是不同权限体系,单独跑一个失败不连累另一个。
    真名按 open_id 关联(CoreHR employment_id 即通讯录 open_id)。
    """
    from . import feishu
    # 只挑库里缺真名的人,拿他们的 open_id 做过滤,避免无谓更新
    missing = crud.list_persons_missing_real_name(db)
    if not missing:
        return schemas.FeishuSyncResp(success=True, message="所有在职人员已有法定姓名", synced=0)
    want_ids = {p.open_id for p in missing}
    try:
        name_map = feishu.fetch_legal_names(only_open_ids=want_ids)
    except Exception as e:
        return schemas.FeishuSyncResp(success=False, message=f"飞书人事拉取失败: {e}")
    n = crud.update_real_names(db, name_map)
    return schemas.FeishuSyncResp(success=True, message=f"已补充 {n} 人法定姓名", synced=n)


@app.get("/api/resume/persons", response_model=schemas.PersonListResp)
def resume_persons(
    q: str | None = None,
    person_id: int | None = None,   # 精确定位单条(关联跳转用)
    linked: bool | None = None,     # None 不限/True 仅已绑定采集/False 仅未绑定
    emp: str | None = None,         # 在职状态:active/left,None 不限
    page: int = 1,
    size: int = 20,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """分页查询简历库人员"""
    total, items = crud.list_persons(db, q, page, size, person_id, linked, emp)
    return schemas.PersonListResp(total=total, items=items)


@app.get("/api/resume/persons/ids", response_model=schemas.PersonIdsResp)
def resume_person_ids(
    q: str | None = None,
    linked: bool | None = None,
    emp: str | None = None,         # 在职状态:active/left,None 不限
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """返回当前筛选条件命中的全部 person_id(不分页),供前端"跨页全选"批量操作用。"""
    ids = crud.list_person_ids_filtered(db, q, linked, emp)
    return schemas.PersonIdsResp(ids=ids)


@app.post("/api/resume/persons", response_model=schemas.PersonOut)
def resume_person_create(
    payload: schemas.PersonCreate,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """手动新增人员(飞书之外的人)。source=manual,飞书同步不会覆盖或删除。
    花名(name)和真实姓名(real_name)都必填。"""
    name = (payload.name or "").strip()
    real_name = (payload.real_name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="花名不能为空")
    if not real_name:
        raise HTTPException(status_code=400, detail="真实姓名不能为空")
    # 花名唯一:已存在同名(飞书同步的或之前手动加的)则拒绝,避免重名混淆
    if crud.get_person_by_name(db, name):
        raise HTTPException(status_code=409, detail=f"花名「{name}」已存在,无法添加")
    person = crud.create_person(
        db, name, real_name, payload.mobile or "", payload.email or "")
    return person


@app.get("/api/resume/persons/name-exists", response_model=schemas.NameExistsResp)
def resume_person_name_exists(
    name: str = "",
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """查花名是否已被占用(手动添加时实时校验用,前端带防抖调)。
    空花名视为未占用,返回 exists=false 交给提交时的必填校验兜底。"""
    name = (name or "").strip()
    if not name:
        return schemas.NameExistsResp(name=name, exists=False)
    p = crud.get_person_by_name(db, name)
    return schemas.NameExistsResp(name=name, exists=bool(p))


@app.get("/api/resume/persons/import-template")
def resume_import_template(user: str = Depends(current_user)):
    """下载批量导入 Excel 模板(表头:花名/真实姓名/手机/邮箱 + 一行示例)。"""
    from . import person_import
    data = person_import.build_template()
    from urllib.parse import quote
    # 文件名用 RFC5987 编码,兼容中文名
    fn = quote("人员导入模板.xlsx")
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fn}"})


@app.post("/api/resume/persons/import-preview",
          response_model=schemas.ImportPreviewResp)
async def resume_import_preview(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """上传 Excel,解析并逐行校验,返回预览(不入库)。前端据此让用户勾选要导入的行。

    每行状态:ok=可导入 / missing=缺必填 / dup=花名已在库 / repeat=文件内花名重复。
    """
    from . import person_import
    if not (file.filename or "").lower().endswith((".xlsx", ".xls")):
        raise HTTPException(status_code=400, detail="仅支持 .xlsx / .xls 文件")
    content = await file.read()
    try:
        raw = person_import.parse_rows(content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    rows: list[schemas.ImportRow] = []
    seen: set[str] = set()          # 文件内已出现的花名(查文件内重复)
    importable = 0
    for i, r in enumerate(raw):
        name = (r.get("name") or "").strip()
        real_name = (r.get("real_name") or "").strip()
        status, reason = "ok", ""
        if not name or not real_name:
            status, reason = "missing", "花名和真实姓名都必填"
        elif name in seen:
            status, reason = "repeat", "文件内花名重复"
        elif crud.get_person_by_name(db, name):
            status, reason = "dup", "花名已存在于库中"
        if name:
            seen.add(name)
        if status == "ok":
            importable += 1
        rows.append(schemas.ImportRow(
            row_no=i + 2,           # +2:表头占第1行,数据从第2行起
            name=name, real_name=real_name,
            mobile=(r.get("mobile") or "").strip(),
            email=(r.get("email") or "").strip(),
            status=status, reason=reason))
    return schemas.ImportPreviewResp(
        total=len(rows), importable=importable, rows=rows)


@app.post("/api/resume/persons/import-confirm",
          response_model=schemas.ImportConfirmResp)
def resume_import_confirm(
    req: schemas.ImportConfirmReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """确认导入:逐行入库。入库前再查一次花名占用(防预览后、确认前被人占了),
    重名/缺必填的跳过。返回实际新增数和跳过数。"""
    added, skipped = 0, 0
    seen: set[str] = set()
    for item in req.rows:
        name = (item.name or "").strip()
        real_name = (item.real_name or "").strip()
        # 兜底:缺必填 / 本批内重复 / 库里已存在 都跳过
        if not name or not real_name or name in seen:
            skipped += 1
            continue
        if crud.get_person_by_name(db, name):
            skipped += 1
            continue
        crud.create_person(db, name, real_name,
                           item.mobile or "", item.email or "")
        seen.add(name)
        added += 1
    return schemas.ImportConfirmResp(
        added=added, skipped=skipped,
        message=f"已导入 {added} 人" + (f",跳过 {skipped} 人" if skipped else ""))


@app.delete("/api/resume/persons/{person_id}")
def resume_person_delete(
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """删除人员。注意:飞书同步来的人删掉后,下次同步仍会回来。"""
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    from . import summary_queue
    with summary_queue.mutation_guard():
        summary_queue.invalidate_person(person_id)
        crud.delete_person(db, person)
    return {"success": True, "message": "已删除"}


@app.patch("/api/resume/persons/{person_id}/disabled", response_model=schemas.PersonOut)
def resume_person_set_disabled(
    person_id: int,
    req: schemas.PersonDisabledReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """启用/禁用人员。禁用=杜绝一切处理:不进匹配/精判,也立即踢出识别/归纳队列。"""
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    crud.set_person_disabled(db, person, req.disabled)
    # 禁用时立即把这个人从两个队列里踢出并回滚在队状态,不等 worker 竞态兜底。
    # 正在识别/归纳的那份无法中断(已在外部服务里跑),由回传/写回处的禁用兜底丢弃结果。
    if req.disabled:
        from . import ocr_queue, summary_queue
        with summary_queue.mutation_guard():
            summary_queue.invalidate_person(person_id)   # 踢出归纳队列(等待+在途作废)
            # 归纳态在排队中的回滚为"未归纳"(识别文字不动)
            if (person.resume_summary_status or "") == "pending":
                crud.set_person_summary(db, person, "", "none")
        # 踢出 OCR 识别队列:清掉还没被 worker 取走的,在队的回滚"待识别"
        if ocr_queue.is_queued(person_id):
            ocr_queue.clear_one(person_id)
        if (person.resume_status or "") in ("queued", "pending"):
            person.resume_status = "uploaded"
            db.commit()
    return schemas.PersonOut.model_validate(person)


@app.post("/api/resume/persons/{person_id}/upload", response_model=schemas.ResumeUploadResp)
async def resume_upload(
    person_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """保存 PDF 原件，由用户主动加入 AI 总结队列。"""
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    if not (file.filename or "").lower().endswith(".pdf"):
        return schemas.ResumeUploadResp(success=False, message="仅支持 PDF 文件")

    os.makedirs(settings.resume_upload_dir, exist_ok=True)
    # 用 open_id + uuid 命名,避免中文名/重名冲突
    filename = f"resume_{person_id}_{uuid.uuid4().hex}.pdf"
    path = os.path.join(settings.resume_upload_dir, filename)
    from .pdf_input import MAX_PDF_BYTES, validate_pdf
    content = await file.read(MAX_PDF_BYTES + 1)
    try:
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(validate_pdf, content)
    except ValueError as error:
        return schemas.ResumeUploadResp(success=False, message=str(error))
    with open(path, "wb") as f:
        f.write(content)

    # 新 PDF 必须同时作废旧归纳及其在途外部请求，避免旧结果写回新文件。
    from . import summary_queue
    with summary_queue.mutation_guard():
        summary_queue.invalidate_person(person_id)
        crud.mark_resume_uploaded(db, person, filename)

    return schemas.ResumeUploadResp(
        success=True, message="上传成功，可点击 AI 总结", resume_status="uploaded", text_len=0)


@app.post("/api/resume/persons/{person_id}/ocr", response_model=schemas.ResumeUploadResp)
def resume_ocr_enqueue(
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """把某人的 OCR 下发为采集节点任务(mode=ocr)。云端不再本进程跑 OCR。

    识别改由本地 OCR 节点做:云端建 mode=ocr 任务(person_id 在 params),
    采集节点(有 ocr 能力)领走 → 下载 PDF → 调本地 OCR 服务 → 回传结果。
    """
    if settings.collector_embedded_browser:
        return resume_summarize(person_id, db, user)

    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    if person.disabled:
        return schemas.ResumeUploadResp(
            success=False, message="该人员已禁用,不参与识别")
    if not person.resume_file:
        return schemas.ResumeUploadResp(success=False, message="该人员还没有上传简历")
    if (person.resume_status or "") in ("queued", "pending"):
        return schemas.ResumeUploadResp(
            success=True, message="已在识别队列中", resume_status=person.resume_status)

    # 新一轮 OCR 会使旧归纳失效；与归纳队列共用同一锁，堵住旧结果回写竞态。
    from . import summary_queue
    with summary_queue.mutation_guard():
        summary_queue.invalidate_person(person_id)
        crud.create_collect_task(db, keyword=person.name or f"person-{person_id}",
                                 params={"person_id": person_id}, mode="ocr")
        crud.set_resume_status(db, person, "queued")
    return schemas.ResumeUploadResp(
        success=True, message="已下发识别任务(等 OCR 节点处理)", resume_status="queued")


@app.post("/api/resume/ocr/batch", response_model=schemas.OcrBatchResp)
def resume_ocr_batch(
    body: schemas.OcrBatchReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """批量把多个人的 OCR 加入队列。一次下发合并为一条任务(所有人在 params.person_ids)。

    非 force(多选/全选):跳过已识别成功(ok)的,不重复识别浪费资源。
    force(单选=重新识别):对已 ok 的也重跑。
    """
    if settings.collector_embedded_browser:
        return resume_summary_batch(body, db, user)

    enqueued = 0
    skipped = 0
    valid_ids = []
    from . import summary_queue
    with summary_queue.mutation_guard():
        for pid in dict.fromkeys(body.person_ids):
            person = crud.get_person(db, pid)
            if not person or not person.resume_file:
                skipped += 1
                continue
            if person.disabled:
                skipped += 1
                continue
            if (person.resume_status or "") in ("queued", "pending"):
                skipped += 1
                continue
            if not body.force and (person.resume_status or "") == "ok":
                skipped += 1
                continue
            summary_queue.invalidate_person(pid)
            crud.set_resume_status(db, person, "queued")
            valid_ids.append(pid)
            enqueued += 1
        if valid_ids:
            crud.create_collect_task(
                db, keyword=f"批量OCR {len(valid_ids)}人",
                params={"person_ids": valid_ids}, mode="ocr")
    return schemas.OcrBatchResp(
        success=True, enqueued=enqueued, skipped=skipped,
        queue_size=crud.count_pending_ocr_tasks(db),
        message=f"已下发识别 {enqueued} 个,跳过 {skipped} 个",
    )


@app.post("/api/resume/ocr/all", response_model=schemas.OcrBatchResp)
def resume_ocr_all(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """全部识别:全库待识别/识别失败且有简历的人一次性入 OCR 队列(合并为一条任务)。

    已识别成功、已在队列的天然不含在内(见 crud.list_person_ids_need_ocr)。
    """
    if settings.collector_embedded_browser:
        return resume_summary_all(db, user)

    enqueued = 0
    valid_ids = []
    from . import summary_queue
    with summary_queue.mutation_guard():
        pids = crud.list_person_ids_need_ocr(db)
        for pid in pids:
            person = crud.get_person(db, pid)
            if not person:
                continue
            summary_queue.invalidate_person(pid)
            crud.set_resume_status(db, person, "queued")
            valid_ids.append(pid)
            enqueued += 1
        if valid_ids:
            crud.create_collect_task(
                db, keyword=f"全部OCR {len(valid_ids)}人",
                params={"person_ids": valid_ids}, mode="ocr")
    return schemas.OcrBatchResp(
        success=True, enqueued=enqueued, skipped=0,
        queue_size=crud.count_pending_ocr_tasks(db),
        message=(f"已下发全部待识别 {enqueued} 人" if enqueued
                 else "没有待识别的简历(都已识别或在队列中)"))


@app.get("/api/resume/ocr/queue", response_model=schemas.OcrQueueResp)
def resume_ocr_queue(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """查询当前 OCR 队列长度(pending+running 的 mode=ocr 任务)。"""
    return schemas.OcrQueueResp(queue_size=crud.count_pending_ocr_tasks(db))


@app.post("/api/resume/ocr/clear", response_model=schemas.QueueClearResp)
def resume_ocr_clear(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """终止识别:取消还没被节点领走的 OCR 任务(pending),对应人员回滚为"待识别"。

    已被节点领走(running)的不动,让它跑完回传(节点那边已在识别,拦不住)。
    running=仍在识别中的任务数,前端据此提示"还有N份在跑完"。
    """
    # 先清超时孤儿(节点重启后卡在 running 永不回传的),再取消未领取的 pending。
    # 两批人员都回滚"待识别",让队列不被卡死任务永久占住。
    expired_pids = crud.expire_stale_ocr_tasks(db)
    cancelled_pids = crud.cancel_pending_ocr_tasks(db)
    for pid in set(expired_pids) | set(cancelled_pids):
        person = crud.get_person(db, pid)
        if person and (person.resume_status or "") in ("queued", "pending"):
            crud.set_resume_status(db, person, "uploaded")
    running = crud.count_running_ocr_tasks(db)
    n_stopped = len(cancelled_pids) + len(expired_pids)
    extra = ""
    if expired_pids:
        extra += f"(含清理 {len(expired_pids)} 个卡死任务)"
    if running:
        extra += f",还有 {running} 份正在识别会跑完"
    return schemas.QueueClearResp(
        success=True, cleared=n_stopped, running=running,
        message=f"已终止 {n_stopped} 个识别任务" + extra)


@app.post("/api/resume/ocr/force-clear-stale", response_model=schemas.QueueClearResp)
def resume_ocr_force_clear_stale(db: Session = Depends(get_db),
                                 user: str = Depends(current_user)):
    """强制清理卡死的 OCR 任务:把 running 超时的孤儿(节点掉线/重启导致)判失败并放行。

    和「终止识别」区别:这个只清超时的 running 孤儿,不动正常排队的 pending。
    专门用来手动解掉"还有N份正在识别"却永远跑不完的卡死状态。
    """
    expired_pids = crud.expire_stale_ocr_tasks(db)
    for pid in expired_pids:
        person = crud.get_person(db, pid)
        if person and (person.resume_status or "") in ("queued", "pending"):
            crud.set_resume_status(db, person, "uploaded")
    running = crud.count_running_ocr_tasks(db)
    return schemas.QueueClearResp(
        success=True, cleared=len(expired_pids), running=running,
        message=(f"已清理 {len(expired_pids)} 个卡死任务,已回滚为待识别"
                 if expired_pids else "没有卡死任务(running 都在超时时间内)"))


@app.post("/api/resume/ocr/reset-queued", response_model=schemas.QueueClearResp)
def resume_ocr_reset_queued(db: Session = Depends(get_db),
                            user: str = Depends(current_user)):
    """强制把所有卡在"排队中"的人员重置为"待识别",并作废其残留 OCR 任务。

    救场用:人员状态停在 queued/pending 但对应任务早已失败/丢失,永远显示"排队中"
    却不会被识别。点这个一次全放行,之后可重新点识别。
    """
    n = crud.reset_stuck_queued_persons(db)
    return schemas.QueueClearResp(
        success=True, cleared=n, running=crud.count_running_ocr_tasks(db),
        message=(f"已把 {n} 个卡在排队中的人员重置为待识别,可重新识别"
                 if n else "没有卡在排队中的人员"))


@app.post("/api/resume/persons/{person_id}/summarize", response_model=schemas.ResumeUploadResp)
def resume_summarize(
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """将原始 PDF 交给配置的 AI，无需 OCR 前置。"""
    from . import summary_queue
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    if person.disabled:
        return schemas.ResumeUploadResp(
            success=False, message="该人员已禁用,不参与归纳")
    if not person.resume_file:
        return schemas.ResumeUploadResp(success=False, message="请先上传 PDF 简历后再总结")

    with summary_queue.mutation_guard():
        if summary_queue.is_queued(person_id):
            return schemas.ResumeUploadResp(
                success=True, message="已在归纳队列中", resume_status="pending")
        crud.mark_summary_pending(db, person)   # 置"归纳中"
        summary_queue.enqueue(person_id)
    return schemas.ResumeUploadResp(
        success=True, message="已加入归纳队列,稍后刷新查看", resume_status="pending")


@app.post("/api/resume/summary/batch", response_model=schemas.OcrBatchResp)
def resume_summary_batch(
    body: schemas.OcrBatchReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """批量将有 PDF 的人员加入 AI 总结队列，不依赖旧识别状态。

    复用 OcrBatchReq/OcrBatchResp(结构一致:一批 person_id → 入队数/跳过数/队列长度)。
    """
    from . import summary_queue
    enqueued = skipped = 0
    # 整批入队与“清除全部归纳”互斥，避免清除到一半又被本请求后半段重新加回来。
    with summary_queue.mutation_guard():
        for pid in dict.fromkeys(body.person_ids):
            person = crud.get_person(db, pid)
            # 没有 PDF 的、已在总结队列里的，跳过
            if not person or not person.resume_file:
                skipped += 1
                continue
            # 禁用的人跳过(跨页全选勾中也在此统一拦,不入归纳队列)
            if person.disabled:
                skipped += 1
                continue
            if summary_queue.is_queued(pid):
                skipped += 1
                continue
            # 非强制模式下,已归纳成功的跳过(跨页全选统一在此拦)
            if not body.force and (person.resume_summary_status or "") == "ok":
                skipped += 1
                continue
            crud.mark_summary_pending(db, person)   # 置"归纳中"
            if summary_queue.enqueue(pid):
                enqueued += 1
            else:
                skipped += 1
    return schemas.OcrBatchResp(
        success=True, enqueued=enqueued, skipped=skipped,
        queue_size=summary_queue.queue_size(),
        message=f"已加入归纳 {enqueued} 个,跳过 {skipped} 个",
    )


@app.post("/api/resume/summary/all", response_model=schemas.OcrBatchResp)
def resume_summary_all(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """将全库有 PDF、未总结且未禁用的人员加入总结队列。"""
    from . import summary_queue
    enqueued = 0
    with summary_queue.mutation_guard():
        # 查询也必须在锁内：否则“全部归纳”先查出 id、清除请求随后完成，旧请求仍会
        # 在清除之后把这些 id 重新入队。
        pids = crud.list_person_ids_need_summary(db)
        for pid in pids:
            if summary_queue.is_queued(pid):
                continue   # 已在归纳队列的不重复入
            person = crud.get_person(db, pid)
            if not person:
                continue
            crud.mark_summary_pending(db, person)
            if summary_queue.enqueue(pid):
                enqueued += 1
    return schemas.OcrBatchResp(
        success=True, enqueued=enqueued, skipped=0,
        queue_size=summary_queue.queue_size(),
        message=(f"已加入全部待归纳 {enqueued} 人" if enqueued
                 else "没有待总结的 PDF 简历"))


@app.post("/api/resume/summary/clear", response_model=schemas.QueueClearResp)
def resume_summary_clear(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """终止归纳:清空归纳队列里还没开始的任务,把它们回滚到"已识别待归纳"。

    归纳态和识别态共用:被清的人识别本来是 ok,只把 resume_summary_status 从 pending
    退回 none 即可(简历文字还在,识别结果不动)。正在归纳的那份跑完不回滚。
    """
    from . import summary_queue
    with summary_queue.mutation_guard():
        cleared = summary_queue.clear()
        for pid in cleared:
            person = crud.get_person(db, pid)
            if person and (person.resume_summary_status or "") == "pending":
                crud.set_person_summary(db, person, "", "none")   # 退回未归纳
        running = summary_queue.queue_size()
    return schemas.QueueClearResp(
        success=True, cleared=len(cleared), running=running,
        message=f"已终止 {len(cleared)} 个待归纳任务"
        + (f",还有 {running} 份正在归纳会跑完" if running else ""))


@app.post("/api/resume/summary/reset-all", response_model=schemas.QueueClearResp)
def resume_summary_reset_all(db: Session = Depends(get_db),
                             user: str = Depends(current_user)):
    """永久清除全部归纳数据，已识别人员统一回到“已识别待归纳”。

    等待中的任务直接移除；已发出的外部 HTTP 请求无法撤回，但会被代际标记作废，返回后
    不再写库。OCR 文件、识别文字和 resume_status 完全不动。
    """
    from . import summary_queue
    with summary_queue.mutation_guard():
        invalidated = summary_queue.invalidate_all()
        cleared = crud.reset_all_resume_summaries(db)
    running = invalidated["running"]
    message = f"已清除 {cleared} 人的归纳数据；已识别人员已退回待归纳"
    if running:
        message += f"；另有 {running} 个在途请求会自然结束，但结果已作废不会写回"
    return schemas.QueueClearResp(
        success=True, cleared=cleared, running=running, message=message)


@app.get("/api/resume/persons/{person_id}/summary", response_model=schemas.ResumeSummaryResp)
def resume_summary(person_id: int, db: Session = Depends(get_db), user: str = Depends(current_user)):
    """查看某人的 AI 归纳结果(结构化字段)。"""
    import json
    from . import summarize
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    data = {}
    if person.resume_summary:
        try:
            data = json.loads(person.resume_summary)
        except Exception:
            data = {}
    return schemas.ResumeSummaryResp(
        summary_status=person.resume_summary_status or "none",
        fields=summarize.SUMMARY_FIELDS,
        summary=data,
    )


@app.post("/api/resume/persons/{person_id}/reparse", response_model=schemas.ResumeUploadResp)
def resume_reparse(
    person_id: int,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """对已上传的简历重新加入识别队列(不重新上传文件)。"""
    if settings.collector_embedded_browser:
        return resume_summarize(person_id, db, user)
    from . import ocr_queue
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    if person.disabled:
        return schemas.ResumeUploadResp(
            success=False, message="该人员已禁用,不参与识别")
    if not person.resume_file:
        return schemas.ResumeUploadResp(success=False, message="该人员还没有上传简历")
    if ocr_queue.is_queued(person_id):
        return schemas.ResumeUploadResp(
            success=True, message="已在队列中", resume_status="queued")

    from . import summary_queue
    with summary_queue.mutation_guard():
        summary_queue.invalidate_person(person_id)
        crud.set_resume_status(db, person, "queued")
        ocr_queue.enqueue(person_id)
    return schemas.ResumeUploadResp(
        success=True, message="已重新加入识别队列", resume_status="queued", text_len=0)


@app.get("/api/resume/persons/{person_id}/texts", response_model=schemas.ResumeTextsResp)
def resume_texts(person_id: int, db: Session = Depends(get_db), user: str = Depends(current_user)):
    """查看某人简历的三路识别内容(文本层 / RapidOCR / PaddleOCR)。"""
    person = crud.get_person(db, person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    return schemas.ResumeTextsResp(
        resume_status=person.resume_status or "none",
        text_layer=person.resume_text_layer or "",
        text_rapid=person.resume_text_rapid or "",
        text_paddle=person.resume_text_paddle or "",
    )


@app.get("/api/resume/persons/{person_id}/file")
def resume_file(person_id: int, db: Session = Depends(get_db), user: str = Depends(current_user)):
    """下载/预览某人的简历 PDF"""
    person = crud.get_person(db, person_id)
    if not person or not person.resume_file:
        raise HTTPException(status_code=404, detail="该人员暂无简历")
    path = os.path.join(settings.resume_upload_dir, person.resume_file)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="简历文件已丢失")
    return FileResponse(path, media_type="application/pdf", filename=person.resume_file)


# —— OCR 节点专用:下载 PDF + 回传识别结果(走 ingest 密钥,机器对机器)——

@app.get("/api/ingest/resume-pdf/{person_id}")
def ingest_resume_pdf(
    person_id: int,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """OCR 节点凭 ingest 密钥下载某人 PDF(用户 token 那条是给浏览器预览的,节点没 token)。"""
    person = crud.get_person(db, person_id)
    if not person or not person.resume_file:
        raise HTTPException(status_code=404, detail="该人员暂无简历")
    path = os.path.join(settings.resume_upload_dir, person.resume_file)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="简历文件已丢失")
    return FileResponse(path, media_type="application/pdf", filename=person.resume_file)


@app.post("/api/ingest/ocr-result", response_model=schemas.IngestResp)
def ingest_ocr_result(
    body: schemas.OcrResultIngest,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """OCR 节点回传识别结果,写回人员简历字段。

    body 含 person_id + layer/paddle/merged/flag。merged 有字置 ok,否则 failed。
    """
    person = crud.get_person(db, body.person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")
    # 竞态兜底:识别中途被禁用,节点仍会把结果回传上来。禁用=杜绝一切处理,丢弃回传
    # 结果、把识别态回滚为"待识别",不写回 OCR 文字(与识别入队闸门首尾呼应)。
    if person.disabled:
        person.resume_status = "uploaded"
        db.commit()
        return schemas.IngestResp(success=True, ingested=0,
                                  message="该人员已禁用,识别结果已丢弃")
    merged = (body.merged or "").strip()
    result = {
        "layer": body.layer or "", "rapid": "", "paddle": body.paddle or "",
        "merged": merged, "flag": body.flag or "",
    }
    status = "ok" if merged else "failed"
    crud.set_person_resume(db, person, result, status)
    return schemas.IngestResp(success=True, ingested=1,
                              message=f"已写回识别结果({len(merged)}字,{status})")


# —— 简历暂存区(收件箱):上传先入库匹配,人工确认再绑定到人员 ——

def _inbox_to_item(db: Session, item) -> schemas.InboxItem:
    """把一条 ResumeInbox 组装成前端用的 InboxItem(带候选人员脱敏信息)。"""
    cand_ids = crud.inbox_candidate_ids(item)
    candidates = []
    for pid in cand_ids:
        p = crud.get_person(db, pid)
        if not p:
            continue
        # 真名库里是密文,先解密再脱敏输出
        try:
            real_plain = crypto.decrypt(p.real_name) if p.real_name else ""
        except Exception:
            real_plain = ""
        candidates.append(schemas.InboxCandidate(
            person_id=p.id,
            name=p.name or "",
            real_name=schemas.mask_name(real_plain),
            has_resume=bool(p.resume_file),
        ))
    return schemas.InboxItem(
        id=item.id,
        orig_filename=item.orig_filename or "",
        guess_name=item.guess_name or "",
        match_status=item.match_status or "none",
        bound_person_id=item.bound_person_id,
        candidates=candidates,
    )


@app.post("/api/resume/inbox/upload", response_model=schemas.InboxUploadResp)
async def inbox_upload(
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """批量上传 PDF 到暂存区:逐个落盘 → 文件名抠姓名 → 反向匹配人员 → 存暂存记录。

    不自动绑定,只给匹配建议;绑定由前端逐条确认。
    """
    from . import resume_match
    os.makedirs(settings.resume_inbox_dir, exist_ok=True)
    created = matched_one = matched_many = unmatched = 0

    # 先只留 PDF,落盘;文件名批量交给 AI 解析姓名(一次请求处理整批)
    pdfs = [f for f in files if (f.filename or "").lower().endswith(".pdf")]
    saved = []   # [(orig_filename, stored, file_hash)]
    dup_skipped = 0   # 内容重复(同一份PDF已在暂存区)被跳过的数
    seen_hashes: set[str] = set()   # 本批内已出现的 hash(同一批传了两个相同文件也去重)
    from .pdf_input import MAX_PDF_BYTES, validate_pdf
    from starlette.concurrency import run_in_threadpool
    invalid = 0
    for f in pdfs:
        content = await f.read(MAX_PDF_BYTES + 1)
        try:
            await run_in_threadpool(validate_pdf, content)
        except ValueError:
            invalid += 1
            continue
        # 内容级去重:算 SHA-256。库里已有同 hash 的暂存记录,或本批已出现过,直接跳过。
        # 内容级比文件名级稳:改了名的同一份 PDF 也认得出,不会重复进暂存区。
        file_hash = hashlib.sha256(content).hexdigest()
        if file_hash in seen_hashes or crud.get_inbox_by_hash(db, file_hash):
            dup_skipped += 1
            continue
        seen_hashes.add(file_hash)
        stored = f"inbox_{uuid.uuid4().hex[:12]}.pdf"
        path = os.path.join(settings.resume_inbox_dir, stored)
        with open(path, "wb") as out:
            out.write(content)
        saved.append((f.filename or "", stored, file_hash))

    # AI 批量抠姓名(内部失败会自动回退正则),返回与 saved 等长
    names = resume_match.guess_names_ai([fn for fn, _, _ in saved])

    # 关键:上传阶段【绝不】自动绑定,只落盘+抠姓名+算匹配状态+存暂存记录。
    # 因为前端是分批(每批10个)上传的,若这里当场绑,同名的第二个号可能还没传上来,
    # 一个"应为many"会被误判成"one"直接绑错人。绑定统一等全部传完后由用户点
    # 「一键绑定唯一匹配」触发——那时全量数据都在,判断才准确。(见记忆 resume-match-full-batch)
    for (orig, stored, file_hash), guess in zip(saved, names):
        cand_ids = resume_match.match_persons(db, orig, guess)
        status = resume_match.match_status(cand_ids)
        crud.create_inbox(db, orig, stored, guess, cand_ids, status,
                          file_hash=file_hash)

        created += 1
        if status == "one":
            matched_one += 1
        elif status == "many":
            matched_many += 1
        else:
            unmatched += 1

    msg = (f"已上传 {created} 份,唯一匹配 {matched_one},"
           f"多候选 {matched_many},未匹配 {unmatched}"
           f"(全部传完后点「一键绑定唯一匹配」)")
    if invalid:
        msg += f";跳过 {invalid} 份无效、加密或超出限制的 PDF（最多 20 MiB、100 页）"
    if dup_skipped:
        msg += f";跳过 {dup_skipped} 份重复文件(内容已在暂存区)"
    return schemas.InboxUploadResp(
        success=(created > 0 or not invalid), message=msg,
        created=created, matched_one=matched_one,
        matched_many=matched_many, unmatched=unmatched,
        dup_skipped=dup_skipped,
    )


@app.get("/api/resume/inbox", response_model=schemas.InboxListResp)
def inbox_list(
    only_unbound: bool = True,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """暂存区列表。默认只看未绑定的(only_unbound=True)。"""
    items = crud.list_inbox(db, only_unbound=only_unbound)
    return schemas.InboxListResp(
        items=[_inbox_to_item(db, it) for it in items],
        total=len(items),
    )


def _do_bind(db: Session, item, person) -> bool:
    """把一条暂存简历绑到某人:复制 PDF 进正式目录、置"待识别"、标 bound、删暂存副本。
    暂存文件丢失返回 False。供接口手动绑定和上传时自动绑定共用。
    """
    import shutil
    src = os.path.join(settings.resume_inbox_dir, item.stored_file)
    if not os.path.exists(src):
        return False
    # 复制到正式简历目录,用 open_id+uuid 命名(与人员页上传一致)
    os.makedirs(settings.resume_upload_dir, exist_ok=True)
    dst_name = f"resume_{person.id}_{uuid.uuid4().hex}.pdf"
    shutil.copyfile(src, os.path.join(settings.resume_upload_dir, dst_name))

    from . import summary_queue
    with summary_queue.mutation_guard():
        summary_queue.invalidate_person(person.id)
        crud.mark_resume_uploaded(db, person, dst_name)   # 置"待识别"
    crud.mark_inbox_bound(db, item, person.id)
    # 暂存文件已转正,删掉暂存副本省空间
    try:
        os.remove(src)
    except OSError:
        pass
    return True


@app.post("/api/resume/inbox/{inbox_id}/bind", response_model=schemas.ResumeUploadResp)
def inbox_bind(
    inbox_id: int,
    body: schemas.InboxBindReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """确认绑定:把某条暂存简历绑到指定人员。绑定后可在人员页点击 AI 总结。"""
    item = crud.get_inbox(db, inbox_id)
    if not item:
        raise HTTPException(status_code=404, detail="暂存记录不存在")
    if item.match_status == "bound":
        return schemas.ResumeUploadResp(success=False, message="该简历已绑定过")
    person = crud.get_person(db, body.person_id)
    if not person:
        raise HTTPException(status_code=404, detail="人员不存在")

    if not _do_bind(db, item, person):
        return schemas.ResumeUploadResp(success=False, message="暂存文件已丢失")
    return schemas.ResumeUploadResp(
        success=True, message="已绑定，可在人员页点击 AI 总结", resume_status="uploaded")


@app.post("/api/resume/inbox/bind-unique", response_model=schemas.BindUniqueResp)
def inbox_bind_unique(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """一键绑定:两阶段,先【全量算完所有映射并判冲突】,再绑。绝不逐条边算边绑。

    为什么必须两阶段(之前逐条绑的致命缺陷):
      逐条绑时,绑完第一份 person 就有了简历;若同一个人有两个号/两份简历(用户明确
      说过会有),第二份撞上来就被当成"目标已有简历"跳过——等于冲突没被识别、还先绑了
      一份可能是错的。正确做法是先把全量映射摊开,做【双向】冲突判定:
        - 一份简历指向多个候选人(same-name 撞车)→ 冲突,不绑;
        - 一个候选人被多份简历指到(两个号/两份简历指同一人)→ 冲突,不绑;
        - 目标本就已有旧简历 → 会覆盖,不绑;
      只有【一份简历 ↔ 一个人,且该人此次只被这一份指到、且无旧简历】才自动绑。
    其余全部留人工。(见记忆 resume-match-full-batch)
    """
    from . import resume_match
    from collections import defaultdict

    items = crud.list_inbox(db, only_unbound=True)

    # 阶段1:全量算映射(正向:一份简历→哪些人;反向:一个人←哪些简历)
    item_cands: dict[int, list[int]] = {}
    person_hits: dict[int, list[int]] = defaultdict(list)
    for it in items:
        cand_ids = resume_match.match_persons(db, it.orig_filename, it.guess_name or "")
        item_cands[it.id] = cand_ids
        for pid in cand_ids:
            person_hits[pid].append(it.id)

    # 阶段2:按全量结果判冲突,只绑干净的 1:1
    bound = skipped_many = skipped_shared = skipped_has_resume = 0
    for it in items:
        cand_ids = item_cands[it.id]
        if len(cand_ids) != 1:
            if len(cand_ids) > 1:
                skipped_many += 1     # 一份简历撞多个账号
            continue
        pid = cand_ids[0]
        if len(person_hits[pid]) > 1:
            skipped_shared += 1       # 这个人被多份简历指到(一人两个号/两份)
            continue
        person = crud.get_person(db, pid)
        if not person:
            continue
        if person.resume_file:
            skipped_has_resume += 1   # 目标已有旧简历,会覆盖,留人工
            continue
        if _do_bind(db, it, person):
            bound += 1

    msg = f"已绑定 {bound} 份(唯一且无冲突)"
    extra = []
    if skipped_many:
        extra.append(f"{skipped_many} 份一简历撞多人")
    if skipped_shared:
        extra.append(f"{skipped_shared} 份多简历指同一人")
    if skipped_has_resume:
        extra.append(f"{skipped_has_resume} 份目标已有旧简历")
    if extra:
        msg += ",需人工处理:" + "、".join(extra)
    return schemas.BindUniqueResp(
        success=True, message=msg, bound=bound,
        skipped_has_resume=skipped_has_resume)


@app.post("/api/resume/inbox/cleanup-missing", response_model=schemas.InboxUploadResp)
def inbox_cleanup_missing(db: Session = Depends(get_db),
                          user: str = Depends(current_user)):
    """清理"文件已丢失"的未绑定暂存记录:磁盘上文件不在了的 DB 记录删掉。

    用于解决历史遗留——挂卷生效前上传的暂存 PDF 随容器重建物理丢失,DB 记录留着一打开
    全 404。这些文件找不回,只能清记录再重新上传。只删未绑定的,已绑定的不动。
    """
    removed = crud.cleanup_missing_inbox(db, settings.resume_inbox_dir)
    return schemas.InboxUploadResp(
        success=True, created=0,
        message=(f"已清理 {removed} 条文件已丢失的暂存记录,可重新上传"
                 if removed else "没有需要清理的记录(暂存文件都在)"))


@app.post("/api/resume/inbox/rematch", response_model=schemas.InboxUploadResp)
def inbox_rematch(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """重新匹配:拿最新人员库,对所有未绑定暂存记录重跑匹配。

    上传时匹配结果是当场算死的,之后人员库更新(补真名/新同步的人)不会自动反映。
    你更新完人员点这个,之前"未匹配"的就能重新对上。不动已绑定的,不重读文件。
    """
    stat = crud.rematch_unbound_inbox(db)
    n, m = stat["rematched"], stat["newly_matched"]
    return schemas.InboxUploadResp(
        success=True, created=0,
        message=(f"已重新匹配,{n} 条状态更新,其中 {m} 条从未匹配变为匹配到人"
                 if n else "重新匹配完成,没有变化(人员库无新增匹配)"))


@app.post("/api/resume/inbox/clear-duplicates", response_model=schemas.InboxUploadResp)
def inbox_clear_duplicates(db: Session = Depends(get_db),
                           user: str = Depends(current_user)):
    """批量删除"候选人已有简历"的暂存记录:之前已绑过、这次重复传上来的多余件。

    只删"候选全都已有简历"的未绑定记录;无候选、或候选里还有人没简历的不动。
    """
    removed = crud.delete_resolved_duplicate_inbox(db, settings.resume_inbox_dir)
    return schemas.InboxUploadResp(
        success=True, created=0,
        message=(f"已删除 {removed} 条重复暂存记录(候选人都已有简历)"
                 if removed else "没有可删的重复记录(没有候选人都已有简历的暂存件)"))


@app.delete("/api/resume/inbox/{inbox_id}")
def inbox_delete(inbox_id: int, db: Session = Depends(get_db), user: str = Depends(current_user)):
    """删除一条暂存记录(连同暂存 PDF 文件)。"""
    item = crud.get_inbox(db, inbox_id)
    if not item:
        raise HTTPException(status_code=404, detail="暂存记录不存在")
    path = os.path.join(settings.resume_inbox_dir, item.stored_file)
    crud.delete_inbox(db, item)
    try:
        os.remove(path)
    except OSError:
        pass
    return {"success": True, "message": "已删除"}


@app.get("/api/resume/inbox/{inbox_id}/file")
def inbox_file(inbox_id: int, db: Session = Depends(get_db), user: str = Depends(current_user)):
    """预览暂存区的 PDF(绑定前先看看内容确认是谁)。"""
    item = crud.get_inbox(db, inbox_id)
    if not item:
        raise HTTPException(status_code=404, detail="暂存记录不存在")
    path = os.path.join(settings.resume_inbox_dir, item.stored_file)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="暂存文件已丢失")
    return FileResponse(path, media_type="application/pdf", filename=item.orig_filename or item.stored_file)


# —— 企业岗位监控 ——
# 采集线(collector 的 company_collect)机器对机器推送,用 ingest 密钥;
# 前端看板走用户 token。两条线鉴权分开,和候选人那套口径一致。

@app.post("/api/ingest/company-jobs", response_model=schemas.CompanyJobsIngestResp)
def ingest_company_jobs(
    req: schemas.CompanyJobsIngestReq,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """接收采集线推送的某品牌一批在招岗位,存成一个完整快照。

    残缺批(采集中途被风控/超时截断)不建正式快照:它若入库,和上批 diff 会把没采到的
    岗位全误判成"下架",还会成为下批的错误基线导致"恢复"时误报新增。宁可本轮无数据,
    也绝不用残缺批污染变动历史。是否残缺由采集端 complete + 数量健全性校验共同判定。
    """
    from . import company_crud
    jobs = req.jobs or []
    if not req.brand_id:
        return schemas.CompanyJobsIngestResp(
            success=False, message="缺少 brand_id,未入库", saved=0)

    # 残缺批判定:①采集端明确标 complete=False;②虽标完整但采到数远少于页面声称总数
    #(expected_total)——低于 60% 视为异常残缺,大概率翻页中断。expected_total=0 时不校验。
    partial = not req.complete
    exp = int(req.expected_total or 0)
    if not partial and exp > 0 and len(jobs) < exp * 0.6:
        partial = True
    if partial:
        # 残缺批:仍刷新真实职类(轻量、无害),但不建快照、不播报,回报提示人工留意
        if req.position_list:
            company_crud.save_brand_positions(db, req.brand_id, req.position_list)
        msg = (f"残缺批(采到 {len(jobs)}/{exp or '?'} 个),未入库快照、不参与变动对比,"
               f"避免误报下架。建议稍后重采。")
        return schemas.CompanyJobsIngestResp(success=False, message=msg, saved=0)

    batch_id = company_crud.save_snapshot(
        db, req.brand_id, req.brand_name, jobs, req.position_lv1)
    # JD 正文单独落库(按 job_id 存一份):只对带正文的岗位 upsert,没取JD的跳过。
    # 残缺批走不到这里(上面已 return),所以和快照一致,不会用残缺数据污染 JD 表。
    company_crud.save_job_jds(db, req.brand_id, req.position_lv1, jobs)
    # 顺手刷新该企业真实职类(前端加关注选职类用)。老采集端不带则跳过。
    if req.position_list:
        company_crud.save_brand_positions(db, req.brand_id, req.position_list)
    # 变动播报:按配置决定是否发群。只对具体分类轨道播报(空分类不采也不播)。
    # 用 BackgroundTasks 异步发,不阻塞节点回报(飞书接口慢也不影响入库返回)。
    from . import company_schedule
    cfg = company_schedule.get_config(db)
    if cfg.get("broadcast") and (req.position_lv1 or "").strip():
        # 【固定整轮汇总】:先登记暂存,等同企业所有分类采完+静默后,由调度器
        # flush_due_summaries 汇总成一条(简要提醒+飞书文档)。已去掉 per_track 立即发。
        background.add_task(_broadcast_company_change, req.brand_id,
                            req.position_lv1, req.brand_name or "")
    return schemas.CompanyJobsIngestResp(
        success=True, message=f"已存快照 {len(jobs)} 个岗位",
        batch_id=batch_id, saved=len(jobs))


def _broadcast_company_change(brand_id: str, position_lv1: str, brand_name: str):
    """后台任务:开独立 session,把本分类变动登记进整轮汇总暂存区(stage_track),
    等同企业静默后由调度器汇总发(简要提醒+飞书文档)。已去掉 per_track 立即发路径。"""
    from .database import SessionLocal
    from . import company_broadcast
    db = SessionLocal()
    try:
        company_broadcast.stage_track(db, brand_id, position_lv1, brand_name)
    finally:
        db.close()


@app.post("/api/ingest/company-positions",
          response_model=schemas.CompanyJobsIngestResp)
def ingest_company_positions(
    req: schemas.CompanyPositionsIngestReq,
    db: Session = Depends(get_db),
    _ok: bool = Depends(verify_ingest_key),
):
    """接收【探测分类】轻量回传:只刷新该企业真实分类,不碰岗位快照。
    对应采集侧 detect_only=True(只取第1页 positionList,不翻页,保护账号)。"""
    from . import company_crud
    if not req.brand_id:
        return schemas.CompanyJobsIngestResp(
            success=True, message="缺 brand_id,未处理", saved=0)
    # 空分类也照常调用:save 是覆盖式,空列表会清空该企业旧分类(清掉历史脏分类,
    # 让无细分分类的公司回退"全部"轨道)。这是"重探一次即自愈脏数据"的关键。
    n = company_crud.save_brand_positions(db, req.brand_id, req.position_list or [])
    # 【对账】以刚探测到的最新分类为准,同步已监控轨道:清掉对方已删的幽灵分类、
    # 更新改名分类的展示名。解决"对方分类变了,我方监控标签没跟着变"的问题。
    # all_position_codes:采集端上报的完整分类清单(含 count=0),宽松对账只删真消失的
    rec = company_crud.reconcile_watch_with_positions(
        db, req.brand_id, req.all_position_codes or [])
    # 对账无清单时(老采集端/未探到)是静默兜底,记一笔便于排查"有幽灵轨道但没删"场景
    if not req.all_position_codes and (rec["removed"] or rec["renamed"]):
        print(f"[对账] brand={req.brand_id} 无完整清单(老采集端?),已回退宽松模式"
              f"(不删,只改名 {rec['renamed']} 条)")
    elif rec["removed"] or rec["renamed"]:
        print(f"[对账] brand={req.brand_id} 删幽灵轨道 {rec['removed']} 条,"
              f"同步改名 {rec['renamed']} 条")
    # 顺手回填企业名到"全部"轨道(加关注时可能没填名)
    if req.brand_name:
        w = company_crud.get_watch(db, req.brand_id, "")
        if w and not w.brand_name:
            w.brand_name = req.brand_name
            db.commit()
    msg = f"已刷新 {n} 个真实分类" if n else "该企业无细分分类(已清空,走「全部」轨道)"
    if rec["removed"] or rec["renamed"]:
        msg += f";同步监控轨道(清失效 {rec['removed']}、改名 {rec['renamed']})"
    return schemas.CompanyJobsIngestResp(success=True, message=msg, saved=n)


@app.get("/api/company/schedule/config",
         response_model=schemas.CompanyScheduleConfigResp)
def get_company_schedule(db: Session = Depends(get_db),
                         user: str = Depends(current_user)):
    """读企业监控自动采集配置 + 下次运行时间(配置页加载用)。"""
    from . import company_schedule, company_scheduler
    cfg = company_schedule.get_config(db)
    return schemas.CompanyScheduleConfigResp(
        config=schemas.CompanyScheduleConfig(**cfg),
        next_run_at=company_scheduler.next_run_time())


@app.put("/api/company/schedule/config",
         response_model=schemas.CompanyScheduleConfigResp)
def put_company_schedule(cfg: schemas.CompanyScheduleConfig,
                         db: Session = Depends(get_db),
                         user: str = Depends(current_user)):
    """存配置并重载调度器(改频率/开关立即生效)。返回落库后的配置+新的下次运行时间。"""
    from . import company_schedule, company_scheduler
    saved = company_schedule.save_config(db, cfg.model_dump())
    company_scheduler.reload()  # 按新配置重建定时任务
    return schemas.CompanyScheduleConfigResp(
        config=schemas.CompanyScheduleConfig(**saved),
        next_run_at=company_scheduler.next_run_time())


@app.post("/api/company/schedule/run-now", response_model=schemas.ScheduleRunResp)
def run_company_schedule_now(db: Session = Depends(get_db),
                             user: str = Depends(current_user)):
    """立即跑一轮:遍历所有关注企业的已开分类轨道,逐个下发采集任务(节点排队慢采)。"""
    from . import company_schedule
    res = company_schedule.run_once(db)
    n = res["dispatched"]
    if n:
        msg = (f"已下发 {n} 条采集任务,覆盖 {res['brands']} 个企业。"
               f"节点逐条采、任务间自动冷却,注意慢速率。")
    elif res.get("reason"):
        msg = res["reason"]
    elif res.get("skipped_dup"):
        msg = f"本轮没有新增任务；{res['skipped_dup']} 条轨道已有任务在排队或执行。"
    else:
        msg = "没有可采的分类轨道。请先在「关注企业」里为企业勾选要监控的分类。"
    return schemas.ScheduleRunResp(success=not res.get("alert", False), dispatched=n,
                                   brands=res["brands"], message=msg)


@app.get("/api/company/schedule/overview",
         response_model=schemas.ScheduleOverviewResp)
def company_schedule_overview(db: Session = Depends(get_db),
                              user: str = Depends(current_user)):
    """自动采集仪表盘概况数字(在线节点/监控企业/任务队列/今日播报/下次运行)。"""
    from . import company_schedule, company_scheduler, feishu_doc
    ov = company_schedule.get_overview(db)
    ov["next_run_at"] = company_scheduler.next_run_time()
    # 本周变动文档链接(只读,绝不新建):有就带上,前端展示可点链接
    doc = feishu_doc.current_week_doc(db)
    if doc:
        ov["doc_url"] = doc["url"]
        ov["doc_week_start"] = doc["week_start"]
        ov["doc_week_end"] = doc["week_end"]
    return schemas.ScheduleOverviewResp(**ov)


@app.get("/api/company/schedule/docs", response_model=schemas.WeekDocListResp)
def company_week_docs(db: Session = Depends(get_db),
                      user: str = Depends(current_user)):
    """所有历史周变动文档列表(最新周在前),供独立「变动文档」页展示。
    只读扫 AppSetting,绝不新建文档,不碰飞书接口。"""
    from . import feishu_doc
    docs = feishu_doc.list_week_docs(db)
    return schemas.WeekDocListResp(
        items=[schemas.WeekDocOut(**d) for d in docs])


# ============ 候选人 search 线:定时采集调度 + 搜索方案 CRUD ============

def _search_plan_to_out(p) -> dict:
    """SearchPlan 行转前端 dict(filters 从 JSON 解析回 dict,datetime→字符串)。"""
    import json as _json
    try:
        flt = _json.loads(p.filters or "{}") or {}
    except Exception:
        flt = {}
    return {
        "id": p.id, "name": p.name or "", "keyword": p.keyword or "",
        "target_count": p.target_count or 20,
        "auto_detail": bool(p.auto_detail), "unlimited_job": bool(p.unlimited_job),
        "target_node": p.target_node or "", "filters": flt,
        "enabled": bool(p.enabled),
        "created_at": p.created_at.strftime("%Y-%m-%d %H:%M:%S") if p.created_at else "",
        "updated_at": p.updated_at.strftime("%Y-%m-%d %H:%M:%S") if p.updated_at else "",
    }


@app.get("/api/search/schedule/config",
         response_model=schemas.SearchScheduleConfigResp)
def get_search_schedule(db: Session = Depends(get_db),
                        user: str = Depends(current_user)):
    """读候选人定时采集配置 + 下次运行时间。"""
    from . import search_schedule, search_scheduler
    cfg = search_schedule.get_config(db)
    return schemas.SearchScheduleConfigResp(
        config=schemas.SearchScheduleConfig(**cfg),
        next_run_at=search_scheduler.next_run_time())


@app.put("/api/search/schedule/config",
         response_model=schemas.SearchScheduleConfigResp)
def put_search_schedule(cfg: schemas.SearchScheduleConfig,
                        db: Session = Depends(get_db),
                        user: str = Depends(current_user)):
    """存配置并重载调度器(改频率/开关立即生效)。"""
    from . import search_schedule, search_scheduler
    saved = search_schedule.save_config(db, cfg.model_dump())
    search_scheduler.reload()
    return schemas.SearchScheduleConfigResp(
        config=schemas.SearchScheduleConfig(**saved),
        next_run_at=search_scheduler.next_run_time())


@app.post("/api/search/schedule/run-now", response_model=schemas.ScheduleRunResp)
def run_search_schedule_now(db: Session = Depends(get_db),
                            user: str = Depends(current_user)):
    """立即跑一轮:遍历所有启用的搜索方案,逐个下发 search 采集任务。"""
    from . import search_schedule
    res = search_schedule.run_once(db)
    n = res["dispatched"]
    if n:
        msg = (f"已下发 {n} 条采集任务。节点逐条采、任务间自动冷却,注意慢速率。")
    elif res.get("reason"):
        msg = res["reason"]
    elif res.get("skipped_dup"):
        msg = f"本轮没有新增任务；{res['skipped_dup']} 个方案已有任务在排队或执行。"
    else:
        msg = "没有可采的搜索方案。请先新建并启用搜索方案。"
    return schemas.ScheduleRunResp(success=not res.get("alert", False), dispatched=n,
                                   brands=res.get("plans", 0), message=msg)


@app.get("/api/search/schedule/overview")
def search_schedule_overview(db: Session = Depends(get_db),
                             user: str = Depends(current_user)):
    """候选人定时采集概况(方案数/今日任务/队列/下次运行)。"""
    from . import search_schedule, search_scheduler
    ov = search_schedule.get_overview(db)
    ov["next_run_at"] = search_scheduler.next_run_time()
    return ov


@app.get("/api/search/plans", response_model=schemas.SearchPlanListResp)
def list_search_plans_ep(db: Session = Depends(get_db),
                         user: str = Depends(current_user)):
    """列所有搜索方案。"""
    rows = crud.list_search_plans(db)
    return schemas.SearchPlanListResp(
        items=[schemas.SearchPlanOut(**_search_plan_to_out(p)) for p in rows])


@app.post("/api/search/plans", response_model=schemas.SearchPlanOut)
def create_search_plan_ep(req: schemas.SearchPlanCreate,
                          db: Session = Depends(get_db),
                          user: str = Depends(current_user)):
    """新建搜索方案。keyword 必填。"""
    if not (req.keyword or "").strip():
        raise HTTPException(status_code=400, detail="搜索关键词不能为空")
    p = crud.create_search_plan(db, req.model_dump())
    return schemas.SearchPlanOut(**_search_plan_to_out(p))


@app.put("/api/search/plans/{plan_id}", response_model=schemas.SearchPlanOut)
def update_search_plan_ep(plan_id: int, req: schemas.SearchPlanCreate,
                          db: Session = Depends(get_db),
                          user: str = Depends(current_user)):
    """改搜索方案(部分更新:只改客户端真正传来的字段)。

    【关键】用 exclude_unset 只导出请求里显式带的字段——SearchPlanCreate 所有字段
    都有默认值,若用 model_dump() 全量导出,未传字段会被当成"要改成默认值",
    把 keyword/filters 等冲掉。exclude_unset 后未传字段不进 dict,crud 的 None
    守卫才真正生效(见 update_search_plan)。
    """
    data = req.model_dump(exclude_unset=True)
    # 传了 keyword 但清空:和 POST 一样拒绝(空 keyword 会让 run_once 永远静默跳过该方案)
    if "keyword" in data and not (data.get("keyword") or "").strip():
        raise HTTPException(status_code=400, detail="搜索关键词不能为空")
    p = crud.update_search_plan(db, plan_id, data)
    if not p:
        raise HTTPException(status_code=404, detail="方案不存在")
    return schemas.SearchPlanOut(**_search_plan_to_out(p))


@app.delete("/api/search/plans/{plan_id}")
def delete_search_plan_ep(plan_id: int, db: Session = Depends(get_db),
                          user: str = Depends(current_user)):
    """删搜索方案。"""
    ok = crud.delete_search_plan(db, plan_id)
    if not ok:
        raise HTTPException(status_code=404, detail="方案不存在")
    return {"ok": True}


def _broadcast_log_to_out(row) -> dict:
    """播报日志行转前端 dict(datetime→字符串,正文截断预览留全文另取)。"""
    return {
        "id": row.id, "title": row.title or "", "text": row.text or "",
        "template": row.template or "orange", "target_chats": row.target_chats or "",
        "sent_count": row.sent_count or 0, "ok": row.ok or 0,
        "source": row.source or "company", "source_name": row.source_name or "",
        "created_at": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else "",
    }


@app.get("/api/company/broadcast/logs", response_model=schemas.BroadcastLogListResp)
def list_broadcast_logs(db: Session = Depends(get_db),
                        user: str = Depends(current_user)):
    """群播报历史(最新在前),供前端查看/重发。"""
    from . import company_crud
    rows = company_crud.list_broadcast_logs(db)
    return schemas.BroadcastLogListResp(
        items=[schemas.BroadcastLogOut(**_broadcast_log_to_out(r)) for r in rows])


@app.post("/api/company/broadcast/logs/{log_id}/resend",
          response_model=schemas.BroadcastActionResp)
def resend_broadcast_log(log_id: int, db: Session = Depends(get_db),
                         user: str = Depends(current_user)):
    """重发某条历史播报(原文案+原目标群再发一次)。"""
    from . import company_broadcast
    res = company_broadcast.resend_log(db, log_id)
    return schemas.BroadcastActionResp(**res)


@app.post("/api/company/broadcast/test", response_model=schemas.BroadcastActionResp)
def test_broadcast(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """测试发送一条到当前配置的目标群,验证飞书群播报通道是否正常。"""
    from . import company_broadcast
    res = company_broadcast.send_test(db)
    return schemas.BroadcastActionResp(**res)


@app.get("/api/company/broadcast/chats", response_model=schemas.BotChatListResp)
def list_bot_chats(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """实时列出机器人当前所在的飞书群(退过的群不会返回),供前端勾选播报目标。

    同时算出配置里已选、但机器人已经不在的「失效群」chat_id(stale):机器人被踢/
    退群后,老配置里那些 id 还留着但发不出去,前端据此标红提示清理。
    """
    from . import feishu_bot, company_schedule
    items = feishu_bot.list_bot_chats_detailed()
    cfg = company_schedule.get_config(db)
    selected = [c.strip() for c in (cfg.get("broadcast_chats") or "").split(",")
                if c.strip()]
    live_ids = {it["chat_id"] for it in items}
    stale = [c for c in selected if c not in live_ids]
    return schemas.BotChatListResp(
        items=[schemas.BotChatOut(**it) for it in items],
        selected=selected, stale=stale)


@app.get("/api/company/{brand_id}/positions",
         response_model=schemas.BrandPositionListResp)
def company_positions(
    brand_id: str, db: Session = Depends(get_db), user: str = Depends(current_user),
):
    """某企业的真实职位分类(带每类岗位数)。前端加关注选职类时按 brand_id 拉这个,
    而不是写死全站分类。没采过的企业返回空列表,前端回退到"全部"。"""
    from . import company_crud
    bid = brand_id.strip()
    rows = company_crud.list_brand_positions(db, bid)
    # count 优先用【实际入库有效数】(最新批次真实行数),没采过的轨道才回退探测值。
    # 探测值是加关注那一刻 BOSS 给的静态分类计数,采集后不更新且常不准。
    live = company_crud.track_live_counts(db, bid)
    # expired_count:各分类已失效数,供下拉切到"已失效"视图时显示对应数字。
    expired = company_crud.track_expired_counts(db, bid)
    return schemas.BrandPositionListResp(
        brand_id=brand_id,
        items=[schemas.BrandPositionOut(
            code=r.position_code, name=r.position_name,
            count=live.get(r.position_code, r.job_count),
            expired_count=expired.get(r.position_code, 0))
            for r in rows])


@app.get("/api/company/brands", response_model=schemas.WatchBrandListResp)
def company_brand_list(db: Session = Depends(get_db), user: str = Depends(current_user)):
    """关注的企业列表(按企业聚合,一企业一行,带已开的分类监控轨道)。"""
    from . import company_crud
    brands = company_crud.list_watch_brands(db)
    return schemas.WatchBrandListResp(
        items=[schemas.WatchBrandOut(**b) for b in brands])


@app.post("/api/company/watch", response_model=schemas.CompanyWatchOut)
def company_watch_add(
    req: schemas.WatchAddReq,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
):
    """加关注企业:建 "" (全部)轨道 = 企业本身。职类监控之后探测再勾选。
    brand_id 从公司主页 URL(/gongsi/<brandId>.html)拿。"""
    from . import company_crud
    brand_id = (req.brand_id or "").strip()
    if not brand_id:
        raise HTTPException(status_code=400, detail="brand_id 不能为空")
    # 加企业固定建 "" 轨道(忽略传入的 position_lv1,职类靠"管理分类"勾选)
    w = company_crud.add_watch(
        db, brand_id, "", "", req.brand_name.strip(), req.note.strip())
    return schemas.CompanyWatchOut.model_validate(w)


@app.put("/api/company/{brand_id}/positions/watch")
def company_set_positions(
    brand_id: str, req: schemas.SetPositionsReq,
    db: Session = Depends(get_db), user: str = Depends(current_user)):
    """设置某企业开启监控哪些职类(探测后勾选)。按 codes 同步职类轨道:
    勾上的建轨道,取消的删轨道,"" 全部轨道不动。职类名从 brand_position 表取。"""
    from . import company_crud
    brand_id = (brand_id or "").strip()
    if not brand_id:
        raise HTTPException(status_code=400, detail="brand_id 不能为空")
    # 从 brand_position 表拿 code->name 映射(展示名),没探测过则用 code 兜底
    positions = company_crud.list_brand_positions(db, brand_id)
    name_map = {p.position_code: p.position_name for p in positions}
    r = company_crud.set_brand_positions_watch(db, brand_id, req.codes, name_map)
    return {"success": True, **r}


@app.delete("/api/company/brand/{brand_id}")
def company_brand_delete(
    brand_id: str, db: Session = Depends(get_db), user: str = Depends(current_user)):
    """取消关注整个企业:删该企业所有轨道("" + 各职类)。快照历史保留。"""
    from . import company_crud
    n = company_crud.delete_brand(db, brand_id.strip())
    if not n:
        raise HTTPException(status_code=404, detail="未关注该企业")
    return {"success": True, "deleted": n}


@app.post("/api/company/brand/delete")
def company_brand_delete_by_body(
    req: schemas.DeleteBrandReq,
    db: Session = Depends(get_db), user: str = Depends(current_user)):
    """按 brand_id(请求体)取消关注整个企业。兼容含特殊字符的脏 brand_id
    ——那种值走路径参数会 404,这里走请求体就能删掉。"""
    from . import company_crud
    n = company_crud.delete_brand(db, (req.brand_id or "").strip())
    if not n:
        raise HTTPException(status_code=404, detail="未关注该企业")
    return {"success": True, "deleted": n}


@app.delete("/api/company/watch/{brand_id}")
def company_watch_delete(
    brand_id: str, position_lv1: str = "",
    db: Session = Depends(get_db), user: str = Depends(current_user)):
    """取消某条监控轨道(quer 参数 position_lv1 指定;空=全部那条)。快照历史保留。"""
    from . import company_crud
    ok = company_crud.delete_watch(db, brand_id, position_lv1)
    if not ok:
        raise HTTPException(status_code=404, detail="未关注该轨道")
    return {"success": True, "message": "已取消关注"}


@app.get("/api/company/{brand_id}/changes", response_model=schemas.CompanyChangesResp)
def company_changes(
    brand_id: str, position_lv1: str = "",
    db: Session = Depends(get_db), user: str = Depends(current_user)):
    """某企业某轨道最近两批的岗位变动 + 当前在招岗位列表。"""
    from . import company_crud
    d = company_crud.diff_latest(db, brand_id, position_lv1)
    return schemas.CompanyChangesResp(
        brand_id=brand_id, position_lv1=position_lv1,
        cur_batch=d["cur_batch"], prev_batch=d["prev_batch"],
        added=d["added"], removed=d["removed"], changed=d["changed"],
        latest_jobs=company_crud.latest_jobs(db, brand_id, position_lv1))


@app.get("/api/company/{brand_id}/change-history",
         response_model=schemas.CompanyChangeHistoryResp)
def company_change_history(
    brand_id: str, position_lv1: str = "",
    db: Session = Depends(get_db), user: str = Depends(current_user)):
    """某企业某轨道的【完整变动历史】:每次采集相对上次的变动,最新在前,可往回翻。"""
    from . import company_crud
    hist = company_crud.change_history(db, brand_id, position_lv1)
    return schemas.CompanyChangeHistoryResp(
        brand_id=brand_id, position_lv1=position_lv1, history=hist)


@app.get("/api/company/{brand_id}/jobs", response_model=schemas.CompanyJobsResp)
def company_jobs(
    brand_id: str, position_lv1: str = "",
    db: Session = Depends(get_db), user: str = Depends(current_user)):
    """某企业某轨道的岗位(岗位专页用):目前在招 + 已失效。

    jobs:最新批次的在招岗位(目前还在的)。
    expired:历史采到过但最新批次没了的岗位(下架/招满),collected_at=最后见到时间。"""
    from . import company_crud
    d = company_crud.latest_jobs_full(db, brand_id, position_lv1)
    expired = company_crud.expired_jobs_full(db, brand_id, position_lv1)
    return schemas.CompanyJobsResp(
        brand_id=brand_id, position_lv1=position_lv1,
        batch_id=d["batch_id"], collected_at=d["collected_at"],
        jobs=d["jobs"], expired=expired)


@app.get("/api/company/{brand_id}/job_jd")
def company_job_jd(
    brand_id: str, job_id: str = "",
    db: Session = Depends(get_db), user: str = Depends(current_user)):
    """取单个岗位的 JD 正文(前端点开某行时按需调,列表不再全量带 JD)。
    job_id 全局唯一,不必带轨道;没有正文返回空串。"""
    from . import company_crud
    jd = company_crud.job_jd(db, brand_id.strip(), job_id.strip())
    return {"brand_id": brand_id, "job_id": job_id, "post_description": jd}


@app.get("/api/company/{brand_id}/export-jobs/table-url")
def company_export_jobs_table_url(
    brand_id: str,
    db: Session = Depends(get_db),
    user: str = Depends(current_user)):
    """只读取该品牌已关联的多维表格链接,没导出过则 url 为空串。纯读不建表。
    前端常驻展示链接用。"""
    from . import job_export
    bid = brand_id.strip()
    if not bid:
        return {"url": ""}
    return {"url": job_export.get_bitable_url(db, bid)}


# ============ 飞书机器人事件订阅回调 ============

def _handle_bot_message(event_body: dict) -> None:
    """处理 @机器人 的文本指令:提取→(写指令鉴权)→路由→回传。同步执行,在线程里跑。"""
    from . import feishu_bot, bot_commands
    info = feishu_bot.extract_message(event_body)
    if not info or not info["text"]:
        return
    # 群聊必须艾特机器人才回(否则群里刷屏太吵);单聊(p2p)本就是对着机器人说,直接回。
    if info["chat_type"] == "group" and not info["mentioned_bot"]:
        return
    # 当前所有指令对全员开放(无写指令)。将来若接入会改配置的写指令,再在这里
    # 按 settings.feishu_admin_id_set 对 info["sender_ids"] 做鉴权即可。
    db = SessionLocal()
    try:
        result = bot_commands.route(info["text"], db)
    finally:
        db.close()
    if result:
        feishu_bot.reply_to_chat(info["chat_id"], result)


@app.post("/api/feishu/event")
async def feishu_event(request: Request, background: BackgroundTasks):
    """飞书事件订阅回调:握手→解密→验签→分流。回调地址填这个 URL。

    机器人消息(im.message.receive_v1)交给指令路由并回传;其余事件先记录。
    """
    from . import feishu_bot
    raw = (await request.body()).decode("utf-8")
    enc_key = settings.feishu_encrypt_key

    # 1) 解密/解析
    try:
        event, was_encrypted = feishu_bot.parse_event_secure(raw, enc_key)
    except Exception as e:
        return JSONResponse({"code": -1, "msg": f"解析失败: {e}"}, status_code=400)

    # 2) URL 验证握手:必须在验签之前(握手包不按事件规则签名)
    if event.get("type") == "url_verification":
        return {"challenge": event.get("challenge")}

    # 3) 反伪造:配了 Encrypt Key 时强制 body 是密文且签名有效
    if enc_key:
        if not was_encrypted:
            return JSONResponse({"code": -1}, status_code=401)
        sig = request.headers.get("X-Lark-Signature", "")
        ts = request.headers.get("X-Lark-Request-Timestamp", "")
        nonce = request.headers.get("X-Lark-Request-Nonce", "")
        if not feishu_bot.verify_signature(ts, nonce, enc_key, raw, sig):
            return JSONResponse({"code": -1}, status_code=401)

    # 4) token 校验(明文模式唯一防线)
    if not feishu_bot.verify_token(event, settings.feishu_verification_token):
        return JSONResponse({"code": -1}, status_code=401)

    # 5) 分流。消息事件走指令,耗时操作(取 token、发消息)丢后台,回调先快速 200。
    event_type, body = feishu_bot.event_type_and_body(event)
    if event_type and "message.receive" in event_type:
        background.add_task(_handle_bot_message, body)
    # 其余事件暂只接收,不处理(保留扩展)。
    return {"code": 0}
