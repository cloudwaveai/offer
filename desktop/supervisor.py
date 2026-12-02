"""监管循环独立于 stdin：退出检测、请求应答和启动取消均有时间界限。"""
import json
import queue
import sys
import threading
import time

import httpx

from . import state
from .processes import ProcessGroup


class CommandInbox:
    def __init__(self, stream):
        self.closed = threading.Event()
        self.messages = queue.Queue(maxsize=64)
        threading.Thread(target=self._read, args=(stream,), daemon=True,
                         name="desktop-control").start()

    def _read(self, stream):
        try:
            for line in stream:
                try:
                    message = json.loads(line)
                    if not isinstance(message, dict):
                        raise ValueError("控制消息必须是对象")
                except (ValueError, TypeError):
                    continue
                if message.get("action") == "shutdown":
                    break
                if self.messages.full():
                    break
                self.messages.put_nowait(message)
        finally:
            self.closed.set()

    def receive(self, timeout=0.5):
        try:
            return self.messages.get(timeout=timeout)
        except queue.Empty:
            return None


class Workers:
    def __init__(self, start_worker, group, environment, emit):
        self.start_worker = start_worker
        self.group = group
        self.environment = environment
        self.emit = emit
        self.processes = {}
        self.logs = []
        self.failed = set()

    def start(self, role):
        log_directory = state.data_root() / "logs"
        log_directory.mkdir(exist_ok=True)
        log_path = log_directory / f"{role}.log"
        # 每次启动最多保留一份历史日志，避免跨重启无限积累。
        if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
            log_path.replace(log_path.with_suffix(".log.1"))
        log = log_path.open("ab")
        self.logs.append(log)
        environment = dict(self.environment)
        if role != "backend":
            environment["OFFER_WORKER_ROLE"] = role
        flag = '--media-worker' if role == 'media' else ('--backend-worker' if role == 'backend' else '--agent-worker')
        self.processes[role] = self.start_worker(flag, environment, log, self.group)

    def check(self):
        for role, process in self.processes.items():
            code = process.poll()
            if code is None or role in self.failed:
                continue
            if role == "backend":
                raise RuntimeError("本地后端退出，请查看 logs/backend.log")
            self.failed.add(role)
            if role == 'media':
                from .media_store import MediaStore
                MediaStore().worker_stopped()
            # 不自动重放采集：已领取的任务可能已经产生外部操作。
            self.emit("worker-failed", role=role, code=code,
                      message=f"{role} 任务进程退出，请重启软件；详情见 logs/{role}.log")

    def status(self):
        return {role: {"pid": process.pid, "running": process.poll() is None}
                for role, process in self.processes.items()}

    def close(self):
        self.group.close()
        try:
            for process in reversed(list(self.processes.values())):
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)
        finally:
            for log in self.logs:
                log.close()


def run(start_worker, emit):
    from crawler.instance_lock import InstanceLock
    lock = InstanceLock("offer-desktop.lock")
    if not lock.acquire():
        raise RuntimeError("采集工作台已经运行")
    workers = None
    try:
        inbox = CommandInbox(sys.stdin)
        runtime = state.create_runtime()
        for name in ("browser_targets.json", "command.json"):
            (state.data_root() / name).unlink(missing_ok=True)
        workers = Workers(start_worker, ProcessGroup(), state.worker_environment(), emit)
        if inbox.closed.is_set():
            return
        workers.start("backend")
        address = f'http://127.0.0.1:{runtime["server_port"]}'
        deadline = time.monotonic() + 45
        with httpx.Client(timeout=0.5, trust_env=False) as client:
            while not inbox.closed.is_set():
                workers.check()
                try:
                    if client.get(address + "/api/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("本地后端启动超时")
                inbox.closed.wait(0.1)
            else:
                return
        emit("ready", **runtime, data_directory=str(state.data_root()))
        while not inbox.closed.is_set():
            workers.check()
            message = inbox.receive()
            if message is None:
                continue
            request_id = message.get("id")
            try:
                action = message.get("action")
                if action == "targets":
                    if len(workers.processes) != 1:
                        raise ValueError("采集器已经启动")
                    targets = message.get("targets", {})
                    from .platforms import PLATFORMS, MEDIA_PLATFORMS
                    if (not isinstance(targets, dict) or not {'recruit','company'}.issubset(targets) or
                            not set(targets).issubset(PLATFORMS) or
                            not all(value == 'native:' + role for role, value in targets.items()) or
                            len(set(targets.values())) != len(targets)):
                        raise ValueError("软件内浏览器页签无效")
                    state.write_json(state.data_root() / "browser_targets.json", targets)
                    for role in state.WORKER_ROLES:
                        workers.start(role)
                    if set(MEDIA_PLATFORMS).issubset(targets):
                        workers.start('media')
                    emit("collector-ready", workers=workers.status())
                elif action != "ping":
                    raise ValueError("未知控制命令")
                if request_id:
                    emit("reply", id=request_id, ok=True, workers=workers.status())
            except ValueError as error:
                if request_id:
                    emit("reply", id=request_id, ok=False, message=str(error))
                else:
                    raise
    finally:
        try:
            if workers is not None:
                workers.close()
        finally:
            lock.release()
