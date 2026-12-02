@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0start_jd_browser.ps1"
set "jd_exit=%ERRORLEVEL%"
echo.
if not "%jd_exit%"=="0" echo Login browser was NOT confirmed ready. Copy the error above.
pause
exit /b %jd_exit%
