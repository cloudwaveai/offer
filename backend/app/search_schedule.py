"""候选人(search 线)定时自动采集:调度配置读写 + 到点遍历搜索方案批量下发。

对称企业线 company_schedule。区别:
  - 遍历的是 SearchPlan(搜索方案表),不是 CompanyWatch;
  - 下发 mode=search 任务(params 从方案的 keyword+filters 还原,带 plan_id 关联);
  - 无变动播报(候选人线不需要),配置更精简。

【风控】任务间冷却 90~180s 由节点侧保证(agent.py),这里只管"到点下发+护栏"。
"""
import json
import logging
import threading

from sqlalchemy.orm import Session

from . import crud

log = logging.getLogger("search_schedule")

SETTING_KEY = "search_schedule"

# 【防双发】run_once 进程内串行锁:调度线程 tick 与手动"立即跑一轮"可能几乎同时进来,
# max_instances=1 只挡同一调度器的并发,挡不住"调度 tick + 手动 run-now"这条跨线程窄窗口。
# 单 worker uvicorn 下进程内锁足够;两者撞上时后到者拿不到锁直接跳过本轮,不重复堆任务(风控)。
_run_lock = threading.Lock()

# 默认配置:出厂关闭,用户在前端开。凌晨低峰跑,避开白天高峰碰风控。
DEFAULT_CONFIG = {
    "enabled": False,
    "mode": "daily",          # daily / every_days / interval
    "hour": 3,
    "minute": 0,
    "interval_days": 1,
    "interval_hours": 12,
    "max_per_round": 20,      # 单轮最多下发多少条 search 任务
    "stale_pending_minutes": 30,
}


def get_config(db: Session) -> dict:
    """读调度配置。没存过返回默认(不写库)。缺字段用默认补齐。"""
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
        db.add(AppSetting(key=SETTING_KEY,
                          value=json.dumps(merged, ensure_ascii=False)))
    db.commit()
    return merged


def _sanitize(cfg: dict) -> dict:
    """把配置数值/枚举夹到合法范围,防非法值把调度器搞挂。"""
    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["mode"] = (cfg["mode"] if cfg.get("mode") in ("daily", "every_days", "interval")
                   else "daily")
    cfg["hour"] = max(0, min(23, int(cfg.get("hour", 3) or 0)))
    cfg["minute"] = max(0, min(59, int(cfg.get("minute", 0) or 0)))
    cfg["interval_days"] = max(1, min(90, int(cfg.get("interval_days", 1) or 1)))
    cfg["interval_hours"] = max(1, min(168, int(cfg.get("interval_hours", 12) or 12)))
    cfg["max_per_round"] = max(1, min(200, int(cfg.get("max_per_round", 20) or 20)))
    cfg["stale_pending_minutes"] = max(5, min(1440,
                                        int(cfg.get("stale_pending_minutes", 30) or 30)))
    return cfg


def _empty_result(reason: str, expired: int = 0, alert: bool = False) -> dict:
    """跳过本轮时的统一空结果。"""
    return {"dispatched": 0, "skipped_dup": 0, "expired": expired,
            "plans": 0, "reason": reason, "alert": alert, "tasks": []}


def run_once(db: Session, from_scheduler: bool = False) -> dict:
    """跑一轮:遍历所有 enabled 的搜索方案,每个方案下发 ONE 条 mode=search 任务。

    params 从方案还原(keyword + 9 个筛选 + target_count 等),额外带 plan_id 关联,
    供去重(active_search_plan_ids)和后续追溯。
    返回 {dispatched, skipped_dup, expired, plans, reason, alert, tasks}。
    """
    cfg = get_config(db)
    if from_scheduler and not cfg.get("enabled"):
        return _empty_result("定时采集已关闭,本轮跳过")
    # 【防双发】拿不到锁说明已有一轮在跑(调度 tick 与手动 run-now 撞上),后到者直接跳过。
    if not _run_lock.acquire(blocking=False):
        log.info("已有一轮 search 定时采集在执行,本轮跳过(防重复下发)")
        return _empty_result("已有一轮在执行,本轮跳过")
    try:
        return _run_once_locked(db, cfg)
    finally:
        _run_lock.release()


def _run_once_locked(db: Session, cfg: dict) -> dict:
    """真正的下发逻辑,已在 _run_lock 保护下执行(见 run_once)。"""
    # 护栏1:作废滞留过久的 pending(过期不候)
    expired = crud.expire_stale_search_tasks(
        db, int(cfg.get("stale_pending_minutes", 30)))
    # 护栏2:没有在线的 recruit 节点,整轮不下发(发告警)
    online = crud.count_online_recruit_nodes(db)
    if online <= 0:
        log.warning("无在线招聘节点,本轮 search 定时采集跳过")
        return _empty_result("无在线招聘采集节点,已跳过本轮(未下发任务)",
                             expired=expired, alert=True)
    max_per_round = int(cfg.get("max_per_round", 20))
    plans = [p for p in crud.list_search_plans(db) if p.enabled]
    # 【性能】一次性取全部未结束任务的 plan_id 集合,循环里 O(1) 判重,
    # 不再对每个方案各扫一遍全表(见 crud.active_search_plan_ids)。
    active_ids = crud.active_search_plan_ids(db)
    dispatched = 0
    skipped_dup = 0
    tasks = []
    for p in plans:
        if dispatched >= max_per_round:
            log.info("达单轮上限 %d,其余方案下轮再发", max_per_round)
            break
        if not (p.keyword or "").strip():
            continue          # 护栏:空关键词方案跳过
        # 去重:该方案已有未结束任务就跳过,不重复堆
        if p.id in active_ids:
            skipped_dup += 1
            continue
        try:
            flt = json.loads(p.filters or "{}") or {}
        except Exception:
            flt = {}
        # params 对齐 main.py 手动下发的 search 分支结构,额外带 plan_id
        params = {
            "plan_id": p.id,
            "target_count": max(1, min(100, int(p.target_count or 20))),
            "pages": 10,                      # 兼容旧节点(结果驱动为主)
            "auto_detail": bool(p.auto_detail),
            "unlimited_job": bool(p.unlimited_job),
            "degree": flt.get("degree") or None,
            "school": flt.get("school") or None,
            "experience": flt.get("experience") or None,
            "age": flt.get("age") or None,
            "gender": flt.get("gender") or None,
            "active": flt.get("active") or None,
            "job_hop": flt.get("job_hop") or None,
            "apply_status": flt.get("apply_status") or None,
            "job_require": flt.get("job_require") or None,
        }
        crud.create_collect_task(db, p.keyword, params, mode="search",
                                 target_node=(p.target_node or ""))
        active_ids.add(p.id)   # 本轮已发,防同轮内万一重复
        dispatched += 1
        tasks.append((p.id, p.name or p.keyword))
    log.info("search 定时下发 %d 条(去重跳过 %d,作废陈旧 %d),在线节点 %d",
             dispatched, skipped_dup, expired, online)
    return {
        "dispatched": dispatched, "skipped_dup": skipped_dup,
        "expired": expired, "plans": len(plans),
        "reason": "", "alert": False, "tasks": tasks,
    }


def get_overview(db: Session) -> dict:
    """聚合概况:方案总数/启用数、今日 search 任务数、pending/running 数。"""
    from datetime import datetime
    from .models import CollectTask, SearchPlan
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    all_plans = db.query(SearchPlan).all()
    enabled_plans = [p for p in all_plans if p.enabled]
    q = db.query(CollectTask).filter(CollectTask.mode == "search")
    pending = q.filter(CollectTask.status == "pending").count()
    running = q.filter(CollectTask.status == "running").count()
    today_tasks = (db.query(CollectTask)
                   .filter(CollectTask.mode == "search",
                           CollectTask.created_at >= today).count())
    return {
        "online_recruit_nodes": crud.count_online_recruit_nodes(db),
        "total_plans": len(all_plans),
        "enabled_plans": len(enabled_plans),
        "pending_tasks": pending,
        "running_tasks": running,
        "today_tasks": today_tasks,
        "enabled": bool(get_config(db).get("enabled")),
    }
