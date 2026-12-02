"""启动常驻 Chrome(固定 CDP 端口),打开登录页。

架构见项目记忆 cdp-fixed-port:用系统 Chrome 带 --remote-debugging-port 启动,
浏览器作为独立进程常驻,后续所有脚本用 connect_over_cdp 连上来复用登录态。

本脚本只做两件事,绝不碰搜索页(遵守克制原则):
  1. 用固定端口 + 持久化 user-data-dir 启动 Chrome
  2. 打开 BOSS 登录页,交给你手动扫码

登录成功后,cookie 落在 user-data-dir,浏览器窗口保持打开。
你可以关掉这个脚本(浏览器不受影响),再去跑 check_login.py 确认登录态。
"""
import os
import subprocess
import sys

from app.config import settings

# 默认打开招聘者端首页(登录态已在 browser_data,会直接进入);
# 可通过命令行参数覆盖:python start_browser.py <url>
HOME_URL = "https://www.zhipin.com/web/chat/index"


def main():
    chrome = settings.chrome_path
    if not os.path.exists(chrome):
        print(f"[错误] 找不到 Chrome: {chrome}")
        print("请在 backend/.env 里设置正确的 CHROME_PATH")
        sys.exit(1)

    user_dir = os.path.abspath(settings.browser_user_data_dir)
    os.makedirs(user_dir, exist_ok=True)

    # 支持命令行覆盖打开地址:python start_browser.py <url>
    url = sys.argv[1] if len(sys.argv) > 1 else HOME_URL

    # 不加 --disable-blink-features(会触发 Chrome 顶部警告条,手动操作也用不上)
    args = [
        chrome,
        f"--remote-debugging-port={settings.cdp_port}",
        f"--user-data-dir={user_dir}",
        "--start-maximized",  # 窗口最大化启动:后续所有 DOM 定位/点击都基于最大化视口
        url,
    ]

    print("=" * 60)
    print(f"启动常驻 Chrome,CDP 端口 {settings.cdp_port}")
    print(f"用户数据目录: {user_dir}")
    print("请在打开的窗口里扫码登录 BOSS。")
    print("登录后可关闭本脚本(浏览器会继续运行),再跑 check_login.py 验证。")
    print("=" * 60)

    # 独立进程启动,不等待、不阻塞;浏览器脱离脚本存活
    subprocess.Popen(args)
    print("[OK] Chrome 已启动。")


if __name__ == "__main__":
    main()
