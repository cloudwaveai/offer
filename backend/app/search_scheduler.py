"""候选人 search 线定时采集调度器:独立 APScheduler 进程内定时器。

对称企业线 company_scheduler,但独立一个 BackgroundScheduler 实例(互不干扰)。
startup 时 start() 挂上;前端改配置后 reload() 重建触发器(改频率立即生效)。
总开关关闭时不注册 job。job 触发时开独立 db session 跑 run_once。
"""
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import search_schedule

log = logging.getLogger("search_scheduler")

# 固定 job id:reload 时先删旧再按新配置加,保证只有一个 search 定时 job
_JOB_ID = "search_auto_collect"

_scheduler: BackgroundScheduler | None = None


def stop():
    global _scheduler
    scheduler, _scheduler = _scheduler, None
    if scheduler is not None and scheduler.running:
        scheduler.shutdown(wait=False)

# 【告警去重】上次发"节点掉线"告警的时刻。interval 模式最短每小时一 tick,
# 节点整夜掉线会每 tick 刷一张红卡——30 分钟内同类告警不重复发(对齐项目
# login-check-before-collect 的 30 分钟去重约定)。
_last_alert_ts = 0.0
_ALERT_DEDUP_SECONDS = 30 * 60


def _job_run():
    """定时器触发的实际动作:开独立 session 跑一轮遍历下发。异常吞掉不让调度器崩。"""
    from .database import SessionLocal
    db = SessionLocal()
    try:
        res = search_schedule.run_once(db, from_scheduler=True)
        log.info("search 定时采集触发完成:%s", res)
        if res.get("alert"):
            _alert(res.get("reason") or "search 定时采集本轮未能执行")
    except Exception as e:
        log.error("search 定时采集触发异常:%s", e)
    finally:
        db.close()


def _alert(reason: str):
    """发一条飞书告警(节点掉线等)。失败不影响调度,吞异常。

    【去重】30 分钟内不重复发同类告警,避免 interval 模式每 tick 刷屏。
    """
    global _last_alert_ts
    import time
    now = time.time()
    if now - _last_alert_ts < _ALERT_DEDUP_SECONDS:
        log.info("search 定时采集告警 30 分钟内已发过,本次跳过:%s", reason)
        return
    try:
        from . import feishu_bot
        feishu_bot.broadcast_to_all_chats(
            f"**候选人定时采集告警**\n\n{reason}\n\n请检查招聘采集节点是否在线。",
            title="候选人定时采集告警", template="red")
        _last_alert_ts = now
    except Exception as e:
        log.error("发送 search 定时采集告警失败:%s", e)


def _build_trigger(cfg: dict):
    """按配置造触发器:
      - interval:每 N 小时(IntervalTrigger)。
      - daily / every_days(且 interval_days==1):每天固定时刻,统一走 CronTrigger。
        两者是同一节奏,用同一实现避免语义分歧——今天该时刻没过就今天触发,过了就明天。
      - every_days(interval_days>1):每 N 天固定时刻(IntervalTrigger)。锚点回退一整个
        周期,让 APScheduler 推算出的首个未来触发点能落在"今天该时刻"(若未过),
        而不是直接跳到 N 天后(修复首次触发跳过今天的问题)。
    """
    mode = cfg.get("mode")
    hour = int(cfg.get("hour", 3))
    minute = int(cfg.get("minute", 0))
    if mode == "interval":
        return IntervalTrigger(hours=int(cfg.get("interval_hours", 12)))
    days = int(cfg.get("interval_days", 1))
    # daily 或 every_days 但每天一次:等价,统一用 cron,语义清晰无跳过今天问题
    if mode == "daily" or days <= 1:
        return CronTrigger(hour=hour, minute=minute)
    # every_days 每 N(>1) 天:IntervalTrigger,锚点回退一个周期纳入今天
    from datetime import datetime, timedelta
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Shanghai")
    except Exception:
        tz = None
    now = datetime.now(tz) if tz else datetime.now()
    today_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    # 锚点 = 今天该时刻 - N 天:APScheduler 从锚点按 N 天步进找首个未来点,
    # 今天该时刻未过则首触发=今天,已过则=N 天后,不会白跳过今天。
    anchor = today_at - timedelta(days=days)
    return IntervalTrigger(days=days, start_date=anchor)


def _apply(cfg: dict):
    """按配置装/卸 job:先移除旧 job;总开关开着才按触发器重新加。"""
    global _scheduler
    if _scheduler is None:
        return
    try:
        _scheduler.remove_job(_JOB_ID)
    except Exception:
        pass
    if cfg.get("enabled"):
        # misfire_grace_time=300:重启只补跑5分钟内错过的,不在白天高峰补跑凌晨任务(碰风控)。
        # coalesce 多次错过合并一次;max_instances=1 上一轮没跑完不并发起第二轮。
        _scheduler.add_job(_job_run, _build_trigger(cfg), id=_JOB_ID,
                           replace_existing=True, misfire_grace_time=300,
                           coalesce=True, max_instances=1)
        log.info("search 定时采集已启用:%s", cfg)
    else:
        log.info("search 定时采集未启用(总开关关闭)")


def start():
    """startup 调用:起调度器,按当前库里配置装 job。"""
    global _scheduler
    if _scheduler is not None:
        return
    _scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    _scheduler.start()
    reload()


def reload():
    """前端改配置后调用:读最新配置,重建 job(改频率/开关立即生效)。"""
    from .database import SessionLocal
    db = SessionLocal()
    try:
        cfg = search_schedule.get_config(db)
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
