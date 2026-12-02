"""启动企业监控专用 Chrome：独立端口与配置目录，复用统一启动器。

端口和目录读取 config.toml，默认沿用 9223 / company_browser_data。
只在启动时打开 BOSS 首页，登录后浏览器保持常驻。
"""
import sys

from crawler.config import settings
from crawler.launcher import launch_chrome


def main():
    print("=" * 60)
    print(f"启动【企业监控线】Chrome(CDP 端口 {settings.company_cdp_port})")
    print(f"开屏页面: {settings.company_start_url}")
    print(f"登录态目录: {settings.company_browser_user_data_dir}")
    print("首次使用请在浏览器窗口里登录企业监控账号。")
    print("=" * 60)
    ok, msg = launch_chrome("company")
    print(("[OK] " if ok else "[错误] ") + msg)
    if not ok:
        sys.exit(1)
    print("本窗口可关闭,浏览器会继续独立运行。")


if __name__ == "__main__":
    main()
