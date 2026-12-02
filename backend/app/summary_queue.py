"""AI 归纳任务队列：线程安全的固定并发 worker 池。

总结耗时主要在等待配置的外部 AI HTTP 服务，因此采用固定数量的常驻线程
并发消费。标准库 Queue/RLock 可安全地被 FastAPI 同步路由线程调用，避免原先跨线程
直接操作 asyncio.Queue 的不确定行为。

状态流转：
    (已有 PDF) → pending(排队/总结中) → ok/failed

清除全部归纳时，已经发出的 HTTP 请求无法强行撤回。队列通过 epoch（任务代际）使清除
前的在途任务失效：请求可以自然结束，但旧代际结果不会再写回数据库。进程重启后，DB
里残留的 pending 会由 recover_pending() 重新入队。
"""
from contextlib import contextmanager
import json
from queue import Empty, Queue
from threading import RLock, Thread
import time
from typing import Callable

from .config import settings
from .database import SessionLocal
from . import crud


_STOP = object()


class SummaryTaskQueue:
    """固定并发、可失效在途任务的线程安全队列。"""

    def __init__(self, concurrency: int, processor: Callable[[int, int], None]):
        self.concurrency = max(1, min(32, int(concurrency or 1)))
        self._processor = processor
        self._queue: Queue = Queue()
        self._lock = RLock()
        self._threads: list[Thread] = []
        # person_id -> 当前有效任务 token。旧任务被“清除全部”或简历变更作废后，
        # 队列里可能暂时还留着旧 item；用 token 精确判断，不能再只用 person_id set，
        # 否则旧 worker 的 finally 会误删后来重新入队的新任务。
        self._queued_tokens: dict[int, tuple[int, int, int]] = {}
        self._running_tokens: set[tuple[int, tuple[int, int, int]]] = set()
        self._person_versions: dict[int, int] = {}
        self._epoch = 0

    @contextmanager
    def mutation_guard(self):
        """把“改 DB 状态 + 改队列”组成一个进程内原子区间。"""
        with self._lock:
            yield

    def start(self) -> int:
        """补足到指定 worker 数；重复调用幂等。"""
        with self._lock:
            self._threads = [t for t in self._threads if t.is_alive()]
            missing = self.concurrency - len(self._threads)
            start_index = len(self._threads)
            for i in range(missing):
                t = Thread(
                    target=self._worker,
                    name=f"summary-worker-{start_index + i + 1}",
                    daemon=True,
                )
                self._threads.append(t)
                t.start()
            return len(self._threads)

    def stop(self, timeout: float = 2.0):
        """进程正常退出时通知 worker 停止；daemon 属性仍负责异常退出兜底。"""
        with self._lock:
            threads = list(self._threads)
        for _ in threads:
            self._queue.put(_STOP)
        deadline = time.monotonic() + max(0.0, timeout)
        for t in threads:
            t.join(timeout=max(0.0, deadline - time.monotonic()))
        with self._lock:
            self._threads = [t for t in self._threads if t.is_alive()]

    def enqueue(self, person_id: int) -> bool:
        """原子去重后入队，任务捕获全局 epoch + 个人版本。"""
        person_id = int(person_id)
        with self._lock:
            if person_id in self._queued_tokens:
                return False
            token = (self._epoch, person_id,
                     self._person_versions.get(person_id, 0))
            self._queued_tokens[person_id] = token
            self._queue.put_nowait((person_id, token))
            return True

    def is_queued(self, person_id: int) -> bool:
        with self._lock:
            return int(person_id) in self._queued_tokens

    def queue_size(self) -> int:
        """等待 + 处理中的任务总数。"""
        with self._lock:
            return len(self._queued_tokens)

    def running_size(self) -> int:
        with self._lock:
            return len(self._running_tokens)

    def clear_waiting(self) -> list[int]:
        """仅清除尚未被 worker 取走的任务；正在调用外部服务的继续完成。"""
        cleared: list[int] = []
        with self._lock:
            while True:
                try:
                    item = self._queue.get_nowait()
                except Empty:
                    break
                if item is _STOP:
                    self._queue.task_done()
                    continue
                person_id, token = item
                self._queue.task_done()
                # 队列里可能是已被个人失效操作淘汰的旧 item；只清当前有效映射。
                if self._queued_tokens.get(person_id) == token:
                    self._queued_tokens.pop(person_id, None)
                    cleared.append(person_id)
        return cleared

    def invalidate_all(self) -> dict:
        """清空等待任务并让全部在途任务结果失效，返回清理统计。"""
        with self._lock:
            self._epoch += 1
            cleared = self.clear_waiting()
            # 留在映射里的都是已被 worker 取走/即将标 running 的旧任务。映射也要
            # 清掉，允许清除后立即重新归纳；旧 worker 用 token 不会误删新任务。
            running = len(self._queued_tokens)
            self._queued_tokens.clear()
            return {"waiting": cleared, "running": running, "epoch": self._epoch}

    def invalidate_person(self, person_id: int) -> bool:
        """简历上传/重识别时只作废某个人的等待或在途归纳结果。"""
        person_id = int(person_id)
        with self._lock:
            self._person_versions[person_id] = \
                self._person_versions.get(person_id, 0) + 1
            return self._queued_tokens.pop(person_id, None) is not None

    def is_current(self, token) -> bool:
        with self._lock:
            try:
                epoch, person_id, version = token
            except (TypeError, ValueError):
                # 兼容维护脚本/旧测试传入纯 epoch；正式任务均使用三元 token。
                return token == self._epoch
            return (epoch == self._epoch and
                    version == self._person_versions.get(person_id, 0))

    def join(self):
        """测试/维护用：等待当前队列任务全部结束。"""
        self._queue.join()

    def _worker(self):
        while True:
            item = self._queue.get()
            if item is _STOP:
                self._queue.task_done()
                return
            person_id, token = item
            with self._lock:
                self._running_tokens.add((person_id, token))
            try:
                # 清除操作可能发生在任务已被 Queue 取走、但尚未真正开始外部请求的缝隙。
                # 这种旧代际任务直接跳过，避免白白消耗一次 API 调用。
                if self.is_current(token):
                    self._processor(person_id, token)
            except Exception as e:
                # 单个人失败不能杀掉常驻 worker；正常业务异常由 _process 自己写 failed。
                print(f"[summary] worker person={person_id} 未处理异常:{e}")
            finally:
                with self._lock:
                    self._running_tokens.discard((person_id, token))
                    if self._queued_tokens.get(person_id) == token:
                        self._queued_tokens.pop(person_id, None)
                self._queue.task_done()


_manager: SummaryTaskQueue | None = None


def _get_manager() -> SummaryTaskQueue:
    global _manager
    if _manager is None:
        _manager = SummaryTaskQueue(settings.summary_concurrency, _process)
    return _manager


@contextmanager
def mutation_guard():
    """供路由把人员状态提交与队列变化放在同一锁内，避免和“清除全部”交叉。"""
    with _get_manager().mutation_guard():
        yield


def enqueue(person_id: int) -> bool:
    return _get_manager().enqueue(person_id)


def queue_size() -> int:
    return _get_manager().queue_size()


def running_size() -> int:
    return _get_manager().running_size()


def is_queued(person_id: int) -> bool:
    return _get_manager().is_queued(person_id)


def clear() -> list[int]:
    return _get_manager().clear_waiting()


def invalidate_all() -> dict:
    return _get_manager().invalidate_all()


def invalidate_person(person_id: int) -> bool:
    return _get_manager().invalidate_person(person_id)


def _process(person_id: int, token: int):
    """读取原始 PDF，调用 AI，按任务代际和文件版本安全写回。"""
    from . import summarize

    db = SessionLocal()
    try:
        person = crud.get_person(db, person_id)
        if not person:
            return
        # 竞态兜底:入队后、真正归纳前这个人可能被禁用。禁用了就不再花 token 归纳,
        # 直接退回"未归纳",与数据层闸门(mark_summary_pending)呼应,做到彻底不处理。
        disabled = crud.is_person_disabled(person)
        filename = person.resume_file or ""
    finally:
        db.close()

    if disabled:
        print(f"[summary] person={person_id} 已被禁用,跳过归纳")
        _write_result(person_id, token, "", "none")
        return

    try:
        from .pdf_input import read_resume_pdf
        content = read_resume_pdf(settings.resume_upload_dir, filename)
        if not _get_manager().is_current(token):
            return
        result = summarize.summarize_pdf(content)
        summary_json = json.dumps(result, ensure_ascii=False)
        status = "ok"
    except Exception as e:
        print(f"[summary] person={person_id} 总结失败:{type(e).__name__}")
        summary_json, status = "", "failed"
    _write_result(person_id, token, summary_json, status, expected_file=filename)


def _write_result(person_id: int, token: int, summary_json: str, status: str, *, expected_file=None) -> bool:
    """仅当前 epoch 的任务可以写回；锁覆盖检查和 DB commit，堵住清除竞态。"""
    manager = _get_manager()
    with manager.mutation_guard():
        if not manager.is_current(token):
            print(f"[summary] person={person_id} 结果已因清除操作作废,跳过写回")
            return False
        db = SessionLocal()
        try:
            person = crud.get_person(db, person_id)
            if not person:
                return False
            if expected_file is not None and person.resume_file != expected_file:
                return False
            if crud.is_person_disabled(person):
                summary_json, status = "", "none"
            crud.set_person_summary(db, person, summary_json, status)
            return True
        finally:
            db.close()


def start_worker() -> int:
    """FastAPI startup 调用：启动配置数量的常驻 worker（默认 10）。"""
    return _get_manager().start()


def stop_workers():
    if _manager is not None:
        _manager.stop()


def recover_pending() -> int:
    """进程重启后把 DB 残留 pending 重新入队。"""
    db = SessionLocal()
    try:
        ids = crud.list_person_ids_by_summary_status(db, ["pending"])
    finally:
        db.close()
    return sum(1 for pid in ids if enqueue(pid))
