@echo off
chcp 65001 >nul
rem 双击起 Chrome 登录 BOSS。等价于命令行 python start_browser.py。
cd /d "%~dp0"
python start_browser.py
echo.
echo 浏览器已起,登录 BOSS 后可关掉本窗口,再用 collect.py 采集。
pause
