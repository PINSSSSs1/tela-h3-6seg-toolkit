@echo off
chcp 65001 >nul
setlocal
title Tela B-F preencode

set "PY=J:\h3\ComfyUI-MINIMAX-20261019\python_embeded\python.exe"
set "SCRIPT=J:\tela sm75\tela_seq_preencode.py"

if not exist "%PY%" (
  echo [ERROR] python not found: %PY%
  pause
  exit /b 1
)
if not exist "%SCRIPT%" (
  echo [ERROR] script not found: %SCRIPT%
  pause
  exit /b 1
)

:again
"%PY%" -u "%SCRIPT%" %*
set RC=%ERRORLEVEL%
if "%RC%"=="10" goto again
if "%RC%"=="0" goto done
echo.
echo [FAILED] exit code %RC%. Read the messages above, fix, then run again.
echo.
pause
exit /b 1

:done
echo.
echo [OK] done. Go back to ComfyUI and run the 6-segment workflow.
echo.
pause
exit /b 0
