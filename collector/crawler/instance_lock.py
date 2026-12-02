"""本机单实例锁:同一时刻只允许一个采集进程操作 9222 浏览器。

【为什么要】两个 agent 进程同时连同一个 Chrome、同时点搜索/翻页,页面状态互相
打架,极易被 BOSS 判成异常行为触发风控。用 OS 级文件锁(msvcrt)保证独占:
锁在进程存活期间由操作系统持有,进程崩了锁自动释放,不会留下僵死锁。

用法:
    lock = InstanceLock()
    if not lock.acquire():
        raise RuntimeError("已有采集进程在运行")
    try:
        ...  # 采集
    finally:
        lock.release()
"""
import os
import tempfile

# 仅 Windows 有 msvcrt;本项目采集节点就是 Windows(见环境),直接依赖它。
import msvcrt


class InstanceLock:
    """基于 msvcrt.locking 的进程级独占锁。非阻塞:拿不到立即返回 False。"""

    def __init__(self, name: str | None = None):
        if name is None:
            from .config import settings
            name = f"offer_collector_{settings.cdp_port}.lock"
        # 锁文件放系统临时目录,避免和项目文件混在一起
        self.path = os.path.join(tempfile.gettempdir(), name)
        self._fh = None

    def acquire(self) -> bool:
        """尝试拿锁。成功返回 True;已被别的进程持有返回 False。"""
        try:
            # 以读写方式打开(不存在则建),锁住第 1 个字节
            self._fh = open(self.path, "a+")
            # a+ 初始位置在文件末尾；必须统一锁第 0 字节，否则每次可能锁不同位置。
            self._fh.seek(0)
            # LK_NBLCK:非阻塞独占锁,拿不到抛 OSError
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            # 记下 pid 便于排查是谁占着
            self._fh.seek(0)
            self._fh.truncate()
            self._fh.write(str(os.getpid()))
            self._fh.flush()
            self._fh.seek(0)
            return True
        except OSError:
            # 已被占用
            if self._fh:
                try:
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None
            return False

    def release(self) -> None:
        """释放锁。进程正常退出时调用;异常退出时 OS 也会自动释放。"""
        if not self._fh:
            return
        try:
            self._fh.seek(0)
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
        except Exception:
            pass
        try:
            self._fh.close()
        except Exception:
            pass
        self._fh = None
