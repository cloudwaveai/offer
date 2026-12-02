"""起常驻 Chrome(固定 CDP 端口),打开 BOSS 搜索页,交给你手动登录。

架构见项目记忆 cdp-fixed-port / chrome-launch-detached:
- 用系统 Chrome 带 --remote-debugging-port 启动,浏览器脱离本脚本独立存活;
- 固定端口 + 持久化 user-data-dir(登录态复用);
- 只打开搜索页,绝不做后续导航(克制原则,见 boss-urls)。

登录成功后 cookie 落在 user-data-dir,浏览器窗口保持打开。可关掉本脚本
(浏览器不受影响),再跑 collect.py 采集。
"""
import sys

from crawler.launcher import launch_chrome


def main():
    print("=" * 56)
    print("启动常驻 Chrome(CDP 端口见 config.toml,默认 9222)")
    print("请在打开的窗口里扫码登录 BOSS(已登录则直接进入搜索页)。")
    print("登录后可关闭本脚本(浏览器会继续运行),再跑 collect.py 采集。")
    print("=" * 56)
    ok, msg = launch_chrome()
    print(("[OK] " if ok else "[错误] ") + msg)
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
