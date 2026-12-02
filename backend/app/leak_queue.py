"""泄密校验任务队列:进程内串行队列,后台单 worker 依次校验。

与 summary_queue 同构:批量绑定时会一次冒出很多校验任务,都要调 DeepSeek,
并发会撞限流/超预算。串行入队,取一个校验一个,天然限速。

队列里放 (geek_id, person_id) 元组,内容/结果都在 DB(leak_check 表)。
状态流转:绑定 → pending(排队+校验中)→ ok(看 verdict)/failed。
进程重启后内存队列清空,DB 里 pending 还在,recover_pending() 重新入队,不丢。
"""
import asyncio

from .database import SessionLocal
from . import crud

# 进程内单例:任务队列 + worker 句柄 + 去重集合
_queue: asyncio.Queue | None = None
_worker_task: asyncio.Task | None = None
_queued: set = set()   # 已在队列的 (geek_id, person_id),防重复入队


def _get_queue() -> asyncio.Queue:
    global _queue
    if _queue is None:
        _queue = asyncio.Queue()
    return _queue


def enqueue(geek_id: str, person_id: int) -> bool:
    """把一条泄密校验任务入队。已在队列里则跳过(去重)。返回是否真的入队。"""
    key = (geek_id, person_id)
    if key in _queued:
        return False
    _queued.add(key)
    _get_queue().put_nowait(key)
    return True


def queue_size() -> int:
    return len(_queued)


async def _worker():
    """串行消费:取一条校验完,再取下一条。单实例常驻。"""
    q = _get_queue()
    while True:
        key = await q.get()
        try:
            await _process(key[0], key[1])
        except Exception:
            # 单个任务失败不能拖垮 worker,吞掉继续下一个
            pass
        finally:
            _queued.discard(key)
            q.task_done()


async def _process(geek_id: str, person_id: int):
    """跑一条校验:取候选人内容 → 调 DeepSeek 判定 → 写回结果与状态。

    调外部 API 是同步阻塞,用 to_thread 丢线程池,别堵事件循环。
    """
    from . import leak_check
    db = SessionLocal()
    try:
        # 解除关联/删除任一侧后不应继续产生付费调用，更不能在旧结果返回后发泄密通报。
        lc = crud.get_leak_check(db, geek_id, person_id)
        if not lc or lc.status != "pending" or not crud.get_link(db, geek_id, person_id):
            return
        if not crud.get_person(db, person_id):
            return
        cand = crud.get_candidate_by_geek_id(db, geek_id)
        if not cand:
            # 候选人没了(被删),记录置失败
            crud.set_leak_result(db, geek_id, person_id, "failed",
                                 reason="候选人记录不存在")
            return
        content, source = leak_check.build_candidate_content(cand)
    finally:
        db.close()

    if not content.strip():
        _write(geek_id, person_id, "failed", source=source,
               reason="候选人无可校验的简历内容(未采集到详情/简要)")
        return

    try:
        result = await asyncio.to_thread(leak_check.check_leak, content)
        written = _write(geek_id, person_id, "ok", verdict=result["verdict"],
                         hits=result["hits"], reason=result["reason"], source=source)
        # 判定泄密:通报机器人加入的所有群。发消息是同步阻塞,丢线程池别堵事件循环。
        if written and result["verdict"] == "leak":
            await asyncio.to_thread(_notify_leak, geek_id, person_id,
                                    result["hits"], result["reason"], source)
    except Exception as e:
        _write(geek_id, person_id, "failed", source=source,
               reason=f"AI 校验出错:{e}")


def _notify_leak(geek_id: str, person_id: int, hits: list, reason: str, source: str):
    """泄密通报:拼一条预警卡片,广播到机器人加入的所有群。

    单开会话取人员姓名(便于群里的人一眼看到是谁)。通报失败不影响校验结果已落库。
    """
    from . import feishu_bot
    name = ""
    db = SessionLocal()
    try:
        person = crud.get_person(db, person_id)
        if person:
            name = person.name or ""
    except Exception:
        pass
    finally:
        db.close()

    hit_text = "\n".join(f"- {h}" for h in (hits or [])) or "(未列出具体命中项)"
    src_label = "详细简历" if source == "detail" else "简要信息"
    text = (
        f"**检测到疑似泄密**\n"
        f"人员:{name or '(未知)'}(person_id={person_id})\n"
        f"来源:采集候选人 {geek_id} 的{src_label}\n"
        f"命中内容:\n{hit_text}\n"
        f"判定理由:{reason or '(无)'}"
    )
    try:
        sent = feishu_bot.broadcast_to_all_chats(text, title="泄密预警", template="red")
        print(f"[leak] 泄密通报已发送 {sent} 个群 (person_id={person_id})")
    except Exception as e:
        print(f"[leak] 泄密通报失败: {e}")


def _write(geek_id: str, person_id: int, status: str, verdict: str = "",
           hits: list | None = None, reason: str = "", source: str = ""):
    """单开会话写回结果(处理耗时中不持有会话)。"""
    db = SessionLocal()
    try:
        return crud.set_leak_result(db, geek_id, person_id, status, verdict,
                                    hits, reason, source) is not None
    finally:
        db.close()


def start_worker():
    """FastAPI startup 调用:起常驻 worker(需在事件循环内调用)。"""
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(_worker())


async def stop_worker():
    global _worker_task
    task, _worker_task = _worker_task, None
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def recover_pending():
    """进程重启后把 DB 里残留的 pending 校验重新入队,避免任务丢失。"""
    db = SessionLocal()
    try:
        rows = crud.list_pending_leak_checks(db)
        keys = [(r.geek_id, r.person_id) for r in rows]
    finally:
        db.close()
    for gid, pid in keys:
        enqueue(gid, pid)
    return len(keys)
