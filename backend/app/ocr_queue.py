"""OCR 任务队列:进程内串行队列,后台单 worker 依次处理。

为什么要串行:PaddleOCR 一份简历吃几十秒、占大量内存,批量并发会直接爆。
所以这里只跑一个 worker,取一个处理一个,处理完再取下一个,天然限流。

队列里只放 person_id,真正的文件路径/识别结果都在 DB。状态流转:
    uploaded(上传待识别)→ queued(入队排队)→ pending(worker 正在识别)→ ok/failed
进程重启后队列(内存)会清空,但 DB 里 queued/pending 状态还在,
recover_pending() 会把它们重新入队,任务不丢。
"""
import asyncio
import os

from .config import settings
from .database import SessionLocal
from . import crud

# 进程内单例:任务队列 + worker 句柄 + 去重集合
_queue: asyncio.Queue | None = None
_worker_task: asyncio.Task | None = None
_queued_ids: set[int] = set()   # 已在队列(排队+处理中)的 person_id,防重复入队


def _get_queue() -> asyncio.Queue:
    """惰性创建队列。asyncio.Queue 不绑定事件循环,put_nowait 随时可用。"""
    global _queue
    if _queue is None:
        _queue = asyncio.Queue()
    return _queue


def enqueue(person_id: int) -> bool:
    """把某人的 OCR 任务入队。已在队列里则跳过(去重)。返回是否真的入队。

    同步函数:用 put_nowait,无界队列不会阻塞,接口里直接调不必 await。
    """
    if person_id in _queued_ids:
        return False
    _queued_ids.add(person_id)
    _get_queue().put_nowait(person_id)
    return True


def queue_size() -> int:
    """当前排队+处理中的任务数,供前端展示。"""
    return len(_queued_ids)


def is_queued(person_id: int) -> bool:
    return person_id in _queued_ids


def clear_one(person_id: int) -> bool:
    """精确踢出某个人的排队任务(禁用人员时用)。返回是否踢出成功。

    asyncio.Queue 不支持按值删除,所以抽空重放:取出全部,丢弃目标那个,其余原样放回。
    正在处理中的那份(不在队列、只在 _queued_ids)踢不了,由 _process 的禁用兜底拦。
    """
    q = _get_queue()
    kept: list[int] = []
    hit = False
    while True:
        try:
            pid = q.get_nowait()
        except asyncio.QueueEmpty:
            break
        q.task_done()
        if pid == person_id:
            hit = True            # 丢弃目标,不放回
        else:
            kept.append(pid)
    for pid in kept:
        q.put_nowait(pid)
    _queued_ids.discard(person_id)
    return hit


def clear() -> list[int]:
    """清空队列:把还没开始的任务全抽出来丢弃,返回被清掉的 person_id 列表。

    正在处理中的那一份已进线程池、无法安全中断,不在队列里,所以不清它——
    它会自然跑完并写回结果。只从 _queued_ids 里减去被抽走的,正在处理的仍留集合中,
    等 worker 的 finally 自行 discard。调用方拿到 cleared 列表去回滚这些人的 DB 状态。
    """
    q = _get_queue()
    cleared: list[int] = []
    while True:
        try:
            pid = q.get_nowait()
        except asyncio.QueueEmpty:
            break
        q.task_done()
        cleared.append(pid)
    _queued_ids.difference_update(cleared)
    return cleared


async def _worker():
    """串行消费:取一个人跑完 OCR,再取下一个。单实例常驻。"""
    q = _get_queue()
    while True:
        person_id = await q.get()
        try:
            await _process(person_id)
        except Exception:
            # 单个任务失败不能拖垮 worker,吞掉继续下一个
            pass
        finally:
            _queued_ids.discard(person_id)
            q.task_done()


async def _process(person_id: int):
    """跑一个人的 OCR:置 pending → 线程池跑识别 → 写回结果。

    OCR 是重同步任务,用 to_thread 丢线程池,别阻塞事件循环(否则整个后端卡死)。
    DB 会话开两段:识别前置 pending、识别后写结果,中间不持有会话(识别耗时长)。
    """
    from . import ocr
    db = SessionLocal()
    try:
        person = crud.get_person(db, person_id)
        if not person or not person.resume_file:
            return
        # 竞态兜底:入队后、真正识别前这个人可能被禁用。禁用了直接回滚"待识别",不再
        # 跑 OCR,与数据层闸门(set_resume_status(queued))呼应,做到彻底不处理。
        if crud.is_person_disabled(person):
            print(f"[ocr] person={person_id} 已被禁用,跳过识别")
            person.resume_status = "uploaded"   # 直接改,不走会拦 queued 的闸门
            db.commit()
            return
        crud.set_resume_status(db, person, "pending")   # 置"识别中"
        path = os.path.join(settings.resume_upload_dir, person.resume_file)
    finally:
        db.close()

    try:
        result = await asyncio.to_thread(ocr.extract_pdf_text, path)
        status = "ok" if (result.get("merged") or "").strip() else "failed"
    except Exception:
        result, status = {}, "failed"

    db = SessionLocal()
    try:
        person = crud.get_person(db, person_id)
        if person:
            crud.set_person_resume(db, person, result, status)
    finally:
        db.close()


def start_worker():
    """FastAPI startup 调用:起常驻 worker(需在事件循环内调用)。"""
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(_worker())


def recover_pending():
    """进程重启后把 DB 里残留的 queued/pending 重新入队,避免任务丢失。

    关键:重启会打断正在识别的那份,它会卡在 pending(识别中)。若不归位,
    它会一直显示"识别中",和真正在跑的那份叠加,看起来像多路并发(其实单 worker 串行)。
    所以恢复时统一把 pending 全拨回 queued(排队中),只有 worker 真正开始处理某人时
    才由 _process 置 pending。这样任何时刻最多一个人显示"识别中",如实反映串行队列。
    """
    db = SessionLocal()
    try:
        ids = crud.list_person_ids_by_resume_status(db, ["queued", "pending"])
        # 把残留 pending 拨回 queued,消除"假并发"的识别中显示
        for pid in ids:
            person = crud.get_person(db, pid)
            if person and (person.resume_status or "") == "pending":
                crud.set_resume_status(db, person, "queued")
    finally:
        db.close()
    for pid in ids:
        enqueue(pid)
    return len(ids)
