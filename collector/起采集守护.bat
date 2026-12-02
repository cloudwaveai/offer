@echo off
chcp 65001 >nul
rem 双击起采集守护:常驻轮询云端任务队列,领到就采、采完回传。
rem 前提:先双击"起浏览器登录.bat"起 Chrome 并登录 BOSS。
cd /d "%~dp0"
echo 采集守护启动中,按 Ctrl+C 停止。
python agent.py
pause
