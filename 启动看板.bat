@echo off
chcp 65001 >nul 2>nul
title 数字人成片台
cd /d "%~dp0"
setlocal

rem 🔴 强制 Python 走 UTF-8（含所有子进程）。
rem    chcp 65001 只改控制台代码页，管不到 .bat 拉起的**后台子进程** ——
rem    那种进程没有控制台，Python 会退回 GBK，日志里的 ▶/🎬 会 UnicodeEncodeError
rem    直接把进程打死，表现就是「黑窗口一闪、8787 打不开」。
rem    详见 tools/h3_common.py 的 patch_stdio() 事故说明。
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8:replace"

set "PY="
call :find_python

if not defined PY (
  echo.
  echo   [X] 没有找到 Python。
  echo       请在 WorkBuddy 里说一句：「帮我装一下运行环境」。
  echo.
  pause
  exit /b 1
)

echo.
echo   ==========================================
echo      数字人成片台  ·  正在启动
echo   ==========================================
echo.
echo   正在检查环境（第一次可能要装 ffmpeg，稍等）...
"%PY%" tools\bootstrap.py --quiet --port 8787

echo   正在拉起后台...
"%PY%" tools\h3_studio.py --background --port 8787
if errorlevel 1 (
  echo.
  echo   [X] 拉起后台这一步就失败了。
  echo.
  pause
  exit /b 1
)

echo   正在确认服务真的起来了...
"%PY%" tools\wait_port.py --port 8787 --timeout 25
if errorlevel 1 goto :boot_fail

start "" "http://127.0.0.1:8787"

echo.
echo   ------------------------------------------
echo    看板已打开： http://127.0.0.1:8787
echo    这个黑窗口可以关掉 —— 后台会继续跑。
echo    电脑关机后再开机：再双击一次本文件即可。
echo   ------------------------------------------
echo.
timeout /t 8
exit /b 0

:boot_fail
echo.
echo   ==========================================
echo    [X] 后台没能起来 —— 看板打不开。
echo   ==========================================
echo    上面已经贴出了最近日志，照里面的提示处理。
echo    实在不行：把本窗口内容截图发我，或把
echo    clients\<客户名>\studio.log 发我。
echo.
pause
exit /b 1

:find_python
if exist "%USERPROFILE%\.workbuddy\binaries\python\versions" (
  for /f "delims=" %%D in ('dir /b /ad /o-n "%USERPROFILE%\.workbuddy\binaries\python\versions" 2^>nul') do (
    if not defined PY if exist "%USERPROFILE%\.workbuddy\binaries\python\versions\%%D\python.exe" (
      set "PY=%USERPROFILE%\.workbuddy\binaries\python\versions\%%D\python.exe"
    )
  )
)
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY if exist "C:\Python312\python.exe" set "PY=C:\Python312\python.exe"
exit /b 0
