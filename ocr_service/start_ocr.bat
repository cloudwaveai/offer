@echo off
rem ==========================================================
rem  Local OCR service launcher (port 8085). Double-click to run.
rem  Runs the docker container (has PaddleOCR + Python 3.12).
rem  NOT native python: this machine's Python 3.14 cannot install paddle.
rem  The collector node calls http://127.0.0.1:8085 for resume OCR.
rem ==========================================================
setlocal

rem Remove any old container with the same name (idempotent: safe to re-run)
docker rm -f offer-ocr-local >nul 2>&1

rem Start OCR container. restart=no so it ONLY runs when you launch it here.
docker run -d --name offer-ocr-local --restart=no ^
  -p 127.0.0.1:8085:8100 ^
  -e OCR_CONCURRENCY=1 ^
  -e OCR_MAX_PAGES=50 ^
  -e OCR_TARGET_WIDTH=2000 ^
  -v ocr-models-local:/models ^
  offer-ocr:latest

if errorlevel 1 (
  echo.
  echo [ERROR] Failed to start OCR container.
  echo   - Is Docker Desktop running?
  echo   - Does image offer-ocr:latest exist? Run: docker images ^| findstr offer-ocr
  echo.
  pause
  exit /b 1
)

echo.
echo [OK] OCR container started on http://127.0.0.1:8085
echo      Model warmup takes ~15s on first call. Check health:
echo        curl http://127.0.0.1:8085/health
echo.
echo  To stop it later: docker stop offer-ocr-local
echo.
pause
