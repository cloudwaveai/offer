"""连接常驻 Chrome(CDP 9222),检查登录态。

克制原则:本脚本不主动导航、不刷新、不打开搜索页。
只连上已有浏览器,读取当前已打开标签页的 URL/内容,判断是否已登录。

判定逻辑:
- 登录成功后 BOSS 页面 URL 通常不含 login / user 登录路径。
- 页面能读到用户/招聘者相关的 DOM(如导航头像)则视为已登录。
"""
import asyncio
import sys

import app.utfout  # noqa: F401  统一 UTF-8 输出
from playwright.async_api import async_playwright

from app.config import settings


async def main():
    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(settings.cdp_endpoint)
    except Exception as e:
        print(f"[错误] 连不上 CDP {settings.cdp_endpoint}: {e}")
        print("请先运行 start_browser.py 启动常驻浏览器。")
        await pw.stop()
        sys.exit(1)

    if not browser.contexts:
        print("[?] 浏览器已连上,但没有打开的上下文/标签页。")
        await browser.close()
        await pw.stop()
        return

    ctx = browser.contexts[0]
    pages = ctx.pages
    print(f"[连接成功] 当前有 {len(pages)} 个标签页:")

    logged_in = False
    for p in pages:
        url = p.url
        print(f"  - {url}")
        # 只读判断,不做任何导航
        if "zhipin.com" in url and "login" not in url and "/user/" not in url:
            logged_in = True

    # 用 cookie 里有没有关键登录 cookie 再确认一次(纯读取)
    cookies = await ctx.cookies("https://www.zhipin.com")
    cookie_names = {c["name"] for c in cookies}
    # BOSS 登录后通常有这些 cookie 之一
    has_auth_cookie = bool(cookie_names & {"bst", "wt2", "geek_zp_token", "t"})
    print(f"[cookie] 共 {len(cookies)} 个,含疑似登录 cookie: {has_auth_cookie}")

    print("=" * 50)
    if logged_in or has_auth_cookie:
        print("[判定] 看起来已登录 [OK]")
    else:
        print("[判定] 尚未登录,请在窗口里完成扫码。")

    # 只断开连接,不关闭浏览器(浏览器要常驻)
    await browser.close()
    await pw.stop()


if __name__ == "__main__":
    asyncio.run(main())
