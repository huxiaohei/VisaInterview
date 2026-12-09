@echo off
chcp 65001 >nul
rem VisaInterview 一键启动（Windows）。双击运行；用法见 docs\使用说明.md
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set "PATH=%USERPROFILE%\.local\bin;%PATH%"

where uv >nul 2>nul
if not errorlevel 1 goto run

echo 第一次使用，正在安装运行工具 uv ……
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
where uv >nul 2>nul
if not errorlevel 1 goto run

echo.
echo 出错了：uv 没有装上。请检查网络后再双击运行一次。
pause
exit /b 1

:run
uv run --no-project --python 3.12 scripts\start_app.py %*
echo.
pause
