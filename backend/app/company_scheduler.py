"""企业监控自动采集调度器:APScheduler 进程内定时器,按配置到点触发 run_once。

startup 时 start() 挂上;前端改配置后 reload() 重建触发器(改频率立即生效)。
总开关关闭时不注册任何 job(等于不跑)。job 触发时开独立 db session 跑 run_once。

用 BackgroundScheduler(线程)而非 asyncio 版:run_once 是同步 DB 操作,线程模型最简单,
不和 FastAPI 的事件循环纠缠。job 内部自己管 session 生命周期。
"""
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import company_schedule

log = logging.getLogger("company_scheduler")

# 固定 job id:reload 时先删旧 job 再按新配置加,保证只有一个自动采集 job
_JOB_ID = "company_auto_collect"
# 整轮汇总 flush job:每分钟扫一次暂存区,把静默期已过的企业汇总发出。常驻,不随配置增删。
_FLUSH_JOB_ID = "company_summary_flush"
# OCR 自愈 job:每 2 分钟扫一次,清超时孤儿 + 回滚僵尸排队人员。常驻,防"重启导致 OCR 卡死"。
_OCR_HEAL_JOB_ID = "ocr_self_heal"

_scheduler: BackgroundScheduler | None = None


def stop():
    global _scheduler
    scheduler, _scheduler = _scheduler, None
    if scheduler is not None and scheduler.running:
        scheduler.shutdown(wait=False)


def _ocr_heal_run():
    """每 2 分钟触发:OCR 自愈,清超时孤儿 + 回滚僵尸排队人员。异常吞掉不让调度器崩。"""
    from .database import SessionLocal
    from . import crud
    db = SessionLocal()
    try:
        res = crud.heal_orphan_ocr(db)
        if res.get("expired") or res.get("revived"):
            log.info("OCR 自愈:清孤儿 %d,回滚僵尸 %d", res["expired"], res["revived"])
    except Exception as e:
        log.error("OCR 自愈异常:%s", e)
    finally:
        db.close()


def _flush_run():
    """每分钟触发:发出所有已过静默期的企业整轮汇总卡片。异常吞掉不让调度器崩。"""
    from .database import SessionLocal
    db = SessionLocal()
    try:
        from . import company_broadcast
        n = company_broadcast.flush_due_summaries(db)
        if n:
            log.info("整轮汇总 flush 发出 %d 家企业", n)
    except Exception as e:
        log.error("整轮汇总 flush 异常:%s", e)
    finally:
        db.close()


def _job_run():
    """定时器触发的实际动作:开独立 session 跑一轮遍历下发。异常吞掉不让调度器崩。

    from_scheduler=True:run_once 会二次确认实时 enabled(用户刚关开关就别跑)。
    若因无在线节点跳过(alert),发一条飞书告警提醒用户节点掉线了。
    """
    from .database import SessionLocal
    db = SessionLocal()
    try:
        res = company_schedule.run_once(db, from_scheduler=True)
        log.info("自动采集触发完成:%s", res)
        if res.get("alert"):
            _alert(res.get("reason") or "自动采集本轮未能执行")
    except Exception as e:
        log.error("自动采集触发异常:%s", e)
    finally:
        db.close()


def _alert(reason: str):
    """发一条飞书告警(节点掉线等)。失败不影响调度,吞异常。"""
    try:
        from . import feishu_bot
        feishu_bot.broadcast_to_all_chats(
            f"**自动采集告警**\n\n{reason}\n\n请检查企业监控采集节点是否在线。",
            title="自动采集告警", template="red")
    except Exception as e:
        log.error("发送自动采集告警失败:%s", e)


def _build_trigger(cfg: dict):
    """按配置造触发器:
      daily      每天固定时刻的 cron;
      every_days 每 N 天、在固定 hour:minute 那一刻跑(IntervalTrigger days=N + 锚定时刻);
      interval   每 N 小时跑一次。
    """
    mode = cfg.get("mode")
    if mode == "interval":
        return IntervalTrigger(hours=int(cfg.get("interval_hours", 12)))
    if mode == "every_days":
        # 每 N 天且要固定时刻:用 IntervalTrigger(days=N),start_date 锚到"今天的 hour:minute"。
        # 若该时刻已过,APScheduler 会自动顺延到下一个满足 (今天时刻 + k*N天) 的未来时间。
        from datetime import datetime
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo("Asia/Shanghai")
        except Exception:
            tz = None
        now = datetime.now(tz) if tz else datetime.now()
        anchor = now.replace(hour=int(cfg.get("hour", 2)),
                             minute=int(cfg.get("minute", 0)),
                             second=0, microsecond=0)
        return IntervalTrigger(days=int(cfg.get("interval_days", 3)),
                               start_date=anchor)
    # daily:每天 hour:minute 跑一次
    return CronTrigger(hour=int(cfg.get("hour", 2)),
                       minute=int(cfg.get("minute", 0)))


def _apply(cfg: dict):
    """按配置装/卸 job:先移除旧 job;总开关开着才按触发器重新加。"""
    global _scheduler
    if _scheduler is None:
        return
    try:
        _scheduler.remove_job(_JOB_ID)
    except Exception:
        pass  # 没有旧 job 就跳过
    if cfg.get("enabled"):
        # misfire_grace_time 调小到 300s:容器在计划时刻前后重启时,只补跑 5 分钟内错过的,
        # 不会在白天高峰突然补跑一次凌晨的任务(违背低峰采集设计,还可能碰风控)。
        # coalesce=True 多次错过合并成一次;max_instances=1 上一轮没跑完不并发起第二轮。
        _scheduler.add_job(_job_run, _build_trigger(cfg), id=_JOB_ID,
                           replace_existing=True, misfire_grace_time=300,
                           coalesce=True, max_instances=1)
        log.info("自动采集已启用:%s", cfg)
    else:
        log.info("自动采集未启用(总开关关闭)")


def start():
    """startup 调用:起调度器,按当前库里的配置装 job。"""
    global _scheduler
    if _scheduler is not None:
        return
    _scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    _scheduler.start()
    # 整轮汇总 flush 常驻 job:每分钟扫暂存区。coalesce 防积压补跑,max_instances=1 防并发。
    _scheduler.add_job(_flush_run, IntervalTrigger(minutes=1), id=_FLUSH_JOB_ID,
                       replace_existing=True, coalesce=True, max_instances=1)
    # OCR 自愈常驻 job:每 2 分钟清超时孤儿 + 回滚僵尸,不依赖节点轮询触发。
    _scheduler.add_job(_ocr_heal_run, IntervalTrigger(minutes=2), id=_OCR_HEAL_JOB_ID,
                       replace_existing=True, coalesce=True, max_instances=1)
    reload()


def reload():
    """前端改配置后调用:读最新配置,重建 job(改频率/开关立即生效)。"""
    from .database import SessionLocal
    db = SessionLocal()
    try:
        cfg = company_schedule.get_config(db)
    finally:
        db.close()
    _apply(cfg)


def next_run_time() -> str:
    """下次运行时间(前端展示用)。未启用/无 job 返回空串。"""
    if _scheduler is None:
        return ""
    job = _scheduler.get_job(_JOB_ID)
    if not job or not job.next_run_time:
        return ""
    return job.next_run_time.strftime("%Y-%m-%d %H:%M:%S")
