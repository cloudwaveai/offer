"""Electron 的本地服务入口与受控子进程调度。"""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if not getattr(sys, "frozen", False):
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "collector")]


def restore_standard_streams():
    # PyInstaller windowed EXE 的标准流为 None，恢复 Electron 传入的管道。
    if sys.platform != "win32":
        return
    import ctypes
    import io
    import msvcrt
    get_handle = ctypes.windll.kernel32.GetStdHandle
    get_handle.restype = ctypes.c_void_p
    for name, number, mode, flags in (
        ("stdin", -10, "rb", os.O_RDONLY),
        ("stdout", -11, "wb", os.O_WRONLY),
        ("stderr", -12, "wb", os.O_WRONLY),
    ):
        if getattr(sys, name) is None:
            handle = get_handle(number)
            if handle and handle != ctypes.c_void_p(-1).value:
                descriptor = msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
                setattr(sys, name, io.TextIOWrapper(os.fdopen(descriptor, mode),
                                                   encoding="utf-8", write_through=True))
        stream = getattr(sys, name)
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def worker_command(flag: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, flag]
    return [sys.executable, str(Path(__file__).resolve()), flag]


def worker_entry(flag: str):
    if flag == '--cli':
        from desktop.cli import main as cli_main
        raise SystemExit(cli_main(sys.argv[2:]))
    if flag == "--bosscompany-parser-worker":
        from crawler.bosscompany_worker import worker_main
        raise SystemExit(worker_main())
    if flag == "--backend-worker":
        from desktop.server import run_server
        run_server()
        return
    if flag == '--media-worker':
        from desktop.media_worker import run
        run()
        return
    if flag == "--agent-worker":
        import agent
        from desktop import state
        role = os.environ["OFFER_WORKER_ROLE"]
        if role not in state.WORKER_ROLES:
            raise ValueError("未知采集角色")
        agent.main([], node_id_override=state.worker_node_id(role), capabilities=[role],
                   refresh_settings=state.refresh_collector_settings)
        return
    if flag == "--self-test":
        from desktop.self_test import run
        run()
        return
    if flag == '--save-visible-media':
        import asyncio
        from desktop.media_snapshot import save_visible_task
        task_id=int(sys.argv[2])
        if task_id<1: raise ValueError('任务 ID 无效')
        result=asyncio.run(save_visible_task(task_id))
        emit('snapshot-saved',task_id=result['id'],status=result['status'],collected=result['collected'])
        return
    if flag == "--service":
        main()
        return
    raise ValueError("未知服务入口")


def start_worker(flag, environment, log, group):
    worker = subprocess.Popen(worker_command(flag), env=environment, cwd=environment["OFFER_DESKTOP_DATA"],
                              stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True,
                              creationflags=subprocess.CREATE_NO_WINDOW)
    group.add(worker)
    return worker


def emit(event, **values):
    print(json.dumps({"event": event, **values}, ensure_ascii=False), flush=True)


def main():
    from desktop.supervisor import run
    run(start_worker, emit)


if __name__ == "__main__":
    restore_standard_streams()
    try:
        worker_entry(sys.argv[1] if len(sys.argv) > 1 else "--service")
    except Exception as error:
        emit("error", message=str(error))
        raise SystemExit(1)
