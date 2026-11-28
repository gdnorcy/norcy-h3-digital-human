@echo off
chcp 65001 >nul 2>nul
title 停止数字人成片台
cd /d "%~dp0"
setlocal

set "PY="
call :find_python

if not defined PY (
  echo   [X] 没有找到 Python，无法停止。
  pause
  exit /b 1
)

echo.
echo   正在停止后台...
"%PY%" tools\stop_board.py

echo.
timeout /t 4
exit /b 0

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
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
exit /b 0
