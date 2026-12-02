"""企业监控自动采集:调度配置读写 + 到点遍历关注列表批量下发采集任务。

配置存 app_setting 表(key='company_schedule'),value 为 JSON。前端可视化配置页读写它。
调度器(APScheduler)按配置的频率到点触发 run_once,遍历所有关注的企业+分类轨道,
逐个下发 mode=company 的采集任务(节点轮询领取,任务间自带 45~90s 冷却,防风控)。

【风控命门】绝不采空分类(position_lv1=''):只遍历已开的具体分类轨道。
"""
import json
import logging

from sqlalchemy.orm import Session

from . import company_crud, crud

log = logging.getLogger("company_schedule")

# 配置在 app_setting 表里的键名
SETTING_KEY = "company_schedule"

# 默认配置:出厂关闭自动采集,避免误触发碰账号。用户在前端开。
#   enabled       自动采集总开关
#   mode          频率模式:'daily'(每天固定时刻) / 'every_days'(每N天固定时刻) / 'interval'(每N小时)
#   hour/minute   daily 与 every_days 模式下每天几点几分跑(本地时区)
#   interval_days every_days 模式下每几天跑一次(在 hour:minute 那一刻)
#   interval_hours interval 模式下每几小时跑一次
#   broadcast     变动播报总开关(固定走整轮汇总→简要提醒+飞书文档)
DEFAULT_CONFIG = {
    "enabled": False,
    "mode": "daily",
    "hour": 2,
    "minute": 0,
    "interval_days": 3,
    "interval_hours": 12,
    "broadcast": True,
    # 【播报固定为"整轮汇总→简要提醒+飞书文档"】(2026-07简化,去掉旧的 per_track/
    # round_summary 分叉)。整轮采完后同企业变动聚合,追写同一份周文档(最新在顶),群里
    # 只发精简提醒+链接。broadcast_doc 只控制"文档不可用时是否降级发完整卡片":
    #   True(默认)=追写文档,失败才降级发卡片;False=直接发汇总卡片(不追文档)。
    "broadcast_doc": True,
    # 单轮下发任务数上限:防止一次灌太多把节点压垮/风控。超限只发前 N 条,其余下轮再发。
    "max_per_round": 50,
    # 目标群 chat_id 列表(逗号分隔字符串,空=发机器人所在的所有群)。定向播报用。
    "broadcast_chats": "",
    # pending 任务多少分钟没被领走就作废(防节点长期离线后恢复狂采陈旧需求)。
    "stale_pending_minutes": 30,
    # 【兜底超时】暂存的变动最多等这么多分钟就强制汇总发送,防某轨道任务卡死/节点掉线导致
    # "永远差一个轨道没采完"而汇总卡永远发不出去。正常触发看的是"整轮所有轨道采完"
    # (brand_all_tracks_done),这个只是兜底上限。取值要覆盖一整轮采集的最坏耗时。
    "round_quiet_minutes": 60,
}


def get_config(db: Session) -> dict:
    """读调度配置。没存过则返回默认配置(不写库)。缺字段用默认补齐(向前兼容)。"""
    from .models import AppSetting
    row = db.query(AppSetting).filter(AppSetting.key == SETTING_KEY).first()
    if not row or not row.value:
        return dict(DEFAULT_CONFIG)
    try:
        saved = json.loads(row.value)
    except Exception:
        return dict(DEFAULT_CONFIG)
    cfg = dict(DEFAULT_CONFIG)
    cfg.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG})
    # 旧库可能留有已下线枚举或越界值；读取时也规整，避免响应模型/调度器被脏配置搞挂。
    return _sanitize(cfg)


def save_config(db: Session, cfg: dict) -> dict:
    """存调度配置(upsert 单行)。只收白名单字段,校验后落库,返回落库后的完整配置。"""
    from .models import AppSetting
    merged = dict(DEFAULT_CONFIG)
    merged.update({k: v for k, v in (cfg or {}).items() if k in DEFAULT_CONFIG})
    merged = _sanitize(merged)
    row = db.query(AppSetting).filter(AppSetting.key == SETTING_KEY).first()
    if row:
        row.value = json.dumps(merged, ensure_ascii=False)
    else:
        row = AppSetting(key=SETTING_KEY,
                         value=json.dumps(merged, ensure_ascii=False))
        db.add(row)
    db.commit()
    return merged


def _sanitize(cfg: dict) -> dict:
    """把配置里的数值/枚举夹到合法范围,防止前端传非法值把调度器搞挂。"""
    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["broadcast"] = bool(cfg.get("broadcast"))
    cfg["broadcast_doc"] = bool(cfg.get("broadcast_doc", True))
    cfg["mode"] = (cfg["mode"] if cfg.get("mode") in ("daily", "every_days", "interval")
                   else "daily")
    # round_quiet_minutes 现为【兜底超时上限】:正常靠"整轮采完"触发,这个只防卡死。
    # 夹到 [5,180] 分钟,默认 60。取值要能覆盖一整轮采集最坏耗时。
    cfg["round_quiet_minutes"] = max(5, min(180,
                                     int(cfg.get("round_quiet_minutes", 60) or 60)))
    # 时刻/间隔夹到合法范围
    cfg["hour"] = max(0, min(23, int(cfg.get("hour", 2) or 0)))
    cfg["minute"] = max(0, min(59, int(cfg.get("minute", 0) or 0)))
    cfg["interval_days"] = max(1, min(90, int(cfg.get("interval_days", 3) or 3)))
    cfg["interval_hours"] = max(1, min(168, int(cfg.get("interval_hours", 12) or 12)))
    cfg["max_per_round"] = max(1, min(500, int(cfg.get("max_per_round", 50) or 50)))
    cfg["stale_pending_minutes"] = max(5, min(1440,
                                        int(cfg.get("stale_pending_minutes", 30) or 30)))
    # 目标群:规整成去空的逗号分隔串(前端可能传 list 或 str)
    chats = cfg.get("broadcast_chats", "")
    if isinstance(chats, list):
        chats = ",".join(str(c).strip() for c in chats if str(c).strip())
    cfg["broadcast_chats"] = (chats or "").strip()
    return cfg


def run_once(db: Session, from_scheduler: bool = False) -> dict:
    """跑一轮:遍历所有关注企业,每个企业下发 ONE 条 mode=company 采集任务。

    该企业所有已开分类轨道打包进 params.tracks,节点侧逐个轨道采集(轨道间自带冷却)。
    不再按分类拆多条任务——一条任务 = 一个企业,任务队列不再被分类轨道撑爆。

    返回 {dispatched, skipped_dup, skipped_no_node, brands, expired, reason, tasks}。
    """
    cfg = get_config(db)
    if from_scheduler and not cfg.get("enabled"):
        return _empty_result("自动采集已关闭,本轮跳过")
    # 护栏:先作废滞留过久的 pending(过期不候)
    expired = crud.expire_stale_company_tasks(
        db, int(cfg.get("stale_pending_minutes", 30)))
    # 护栏:没有在线的 company 节点,整轮不下发
    online = crud.count_online_company_nodes(db)
    if online <= 0:
        log.warning("无在线企业监控节点,本轮自动采集跳过")
        return _empty_result("无在线企业监控节点,已跳过本轮(未下发任务)",
                             expired=expired, alert=True)
    max_per_round = int(cfg.get("max_per_round", 50))
    watches = company_crud.list_watches_for_schedule(db)
    # 按 brand_id 聚合:一个企业一条任务,tracks 数组存所有分类轨道
    brand_watches: dict[str, list] = {}
    _brand_order: list[str] = []   # 保持调度轮转顺序
    for w in watches:
        pos = (w.position_lv1 or "").strip()
        if not pos:
            continue           # 护栏:跳过"全部"轨道
        if w.brand_id not in brand_watches:
            brand_watches[w.brand_id] = []
            _brand_order.append(w.brand_id)
        brand_watches[w.brand_id].append(w)
    dispatched = 0
    skipped_dup = 0
    brands = set()
    dispatched_tracks = []
    for brand_id in _brand_order:
        ws = brand_watches[brand_id]
        if dispatched >= max_per_round:
            log.info("达单轮上限 %d,其余企业下轮再发", max_per_round)
            break
        # 该企业已有未结束任务,跳过(一条任务覆盖所有轨道)
        if crud.has_active_company_task(db, brand_id):
            skipped_dup += 1
            continue
        bname = ws[0].brand_name or ""
        tracks = []
        for w in ws:
            pos = w.position_lv1 or ""
            tracks.append({
                "position_lv1": pos,
                "known_job_ids": company_crud.jd_job_ids(db, brand_id, pos),
            })
        params = {
            "brand_id": brand_id,
            "brand_name": bname,
            "detect_only": False,
            "collect_jd": True,
            "tracks": tracks,
        }
        crud.create_collect_task(db, bname, params, mode="company")
        dispatched += 1
        brands.add(brand_id)
        dispatched_tracks.append((brand_id, "", bname))
    log.info("自动采集下发 %d 条(去重跳过 %d,作废陈旧 %d),覆盖 %d 企业,在线节点 %d",
             dispatched, skipped_dup, expired, len(brands), online)
    return {
        "dispatched": dispatched, "skipped_dup": skipped_dup,
        "skipped_no_node": 0, "brands": len(brands), "expired": expired,
        "reason": "", "alert": False, "tasks": dispatched_tracks,
    }


def _empty_result(reason: str, expired: int = 0, alert: bool = False) -> dict:
    """跳过本轮时的统一空结果(带原因,供接口/告警展示)。"""
    return {"dispatched": 0, "skipped_dup": 0, "skipped_no_node": 0,
            "brands": 0, "expired": expired, "reason": reason,
            "alert": alert, "tasks": []}


def get_overview(db: Session) -> dict:
    """聚合仪表盘概况数字。all 来自现有表实时统计,不落新数据。

    返回:在线企业节点数、监控企业数、分类轨道数、今日采集任务数、pending/running 数、
    今日播报数、总关注企业(含全部轨道去重)。下次运行时间由接口层补(避免循环依赖)。
    """
    from datetime import datetime
    from .models import CollectTask, BroadcastLog
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    watches = company_crud.list_watches(db)
    brands = {w.brand_id for w in watches}
    tracks = [w for w in watches if (w.position_lv1 or "").strip()]

    # company 任务计数(按状态 + 今日下发)
    q = db.query(CollectTask).filter(CollectTask.mode == "company")
    pending = q.filter(CollectTask.status == "pending").count()
    running = q.filter(CollectTask.status == "running").count()
    today_tasks = (db.query(CollectTask)
                   .filter(CollectTask.mode == "company",
                           CollectTask.created_at >= today).count())
    # 今日播报数
    today_casts = (db.query(BroadcastLog)
                   .filter(BroadcastLog.created_at >= today).count())

    return {
        "online_company_nodes": crud.count_online_company_nodes(db),
        "watch_brands": len(brands),
        "watch_tracks": len(tracks),
        "pending_tasks": pending,
        "running_tasks": running,
        "today_tasks": today_tasks,
        "today_broadcasts": today_casts,
        "enabled": bool(get_config(db).get("enabled")),
    }
