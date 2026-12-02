"""启动带调试端口的 Chrome(系统内功能,替代原来的 .bat)。

关键点:
- 用 DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP 让 Chrome 完全脱离
  后端进程独立存活。后端重启/关闭都不影响已开的 Chrome。
- 固定端口 9222 + 持久化 user-data-dir(browser_data),登录态复用。
- 只负责"起浏览器到搜索页",绝不做后续导航(克制原则,见 boss-urls)。
"""
import os
import subprocess
import sys

from .config import settings

# 常见 Chrome 安装路径(settings.chrome_path 优先)
_FALLBACK_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def find_chrome() -> str | None:
    """定位 Chrome 可执行文件"""
    if settings.chrome_path and os.path.exists(settings.chrome_path):
        return settings.chrome_path
    for p in _FALLBACK_PATHS:
        if os.path.exists(p):
            return p
    return None


def launch_chrome(line: str = "recruit") -> tuple[bool, str]:
    """启动脱离式 Chrome。返回 (是否成功, 提示信息)。"""
    if settings.embedded_browser:
        return False, "请使用软件内的账号页签登录"
    chrome = find_chrome()
    if not chrome:
        return False, "找不到 Chrome,请在 backend/.env 设置 CHROME_PATH"

    if line not in ("recruit", "company"):
        raise ValueError("未知浏览器采集线")
    company = line == "company"
    port = settings.company_cdp_port if company else settings.cdp_port
    url = settings.company_start_url if company else settings.search_url
    user_dir = os.path.abspath(
        settings.company_browser_user_data_dir if company else settings.browser_user_data_dir)
    os.makedirs(user_dir, exist_ok=True)

    chrome_args = [
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={user_dir}",
        "--start-maximized",  # 窗口最大化启动:后续所有 DOM 定位/点击都基于最大化视口
        url,
    ]

    try:
        if sys.platform == "win32":
            # 用 cmd 的 start 启动:start 出来的进程由系统 shell 接管,
            # 【不挂在后端进程子树里】,后端重启/被杀都不会连累 Chrome。
            # start 第一个 "" 是窗口标题占位(路径带空格时必需)。
            cmd = ["cmd", "/c", "start", "", chrome, *chrome_args]
            subprocess.Popen(
                cmd,
                creationflags=subprocess.CREATE_NO_WINDOW,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                [chrome, *chrome_args],
                start_new_session=True,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except Exception as e:
        return False, f"启动失败: {e}"

    return True, "Chrome 已启动,请在窗口里登录 BOSS(已登录可直接使用)"
