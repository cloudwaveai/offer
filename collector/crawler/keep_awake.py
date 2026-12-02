"""任务执行期间阻止系统息屏/睡眠:纯 Windows 系统电源管理 API,不碰浏览器/网络,
跟 BOSS 风控毫无关系(BOSS 完全看不到这个调用)。

用途:采集任务常常跑几分钟到十几分钟,电脑没人操作容易触发系统自动锁屏/睡眠,
睡眠会挂起 Chrome 后台进程,导致采集中断、任务卡死。用 SetThreadExecutionState
告诉系统"现在有任务在跑,别睡"。任务结束立即恢复默认电源策略,不影响正常省电。

非 Windows 平台(开发机上跑测试等)静默跳过,不报错。
"""
import logging
import sys

log = logging.getLogger("keep_awake")

# Windows 电源管理标志位(WinAPI 常量,固定值)
_ES_CONTINUOUS = 0x80000000        # 持续生效,直到下次调用清除
_ES_SYSTEM_REQUIRED = 0x00000001   # 阻止系统睡眠
_ES_DISPLAY_REQUIRED = 0x00000002  # 阻止显示器关闭(锁屏后台仍可能被系统睡眠影响)

_is_windows = sys.platform == "win32"


def prevent_sleep() -> None:
    """任务开始时调用:阻止系统睡眠 + 关显示器。非 Windows 静默跳过。"""
    if not _is_windows:
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(
            _ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED)
    except Exception as e:
        log.warning("阻止息屏失败(不影响采集主流程): %s", e)


def allow_sleep() -> None:
    """任务结束时调用:恢复系统默认电源策略。非 Windows 静默跳过。"""
    if not _is_windows:
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
    except Exception as e:
        log.warning("恢复息屏策略失败(不影响采集主流程): %s", e)
