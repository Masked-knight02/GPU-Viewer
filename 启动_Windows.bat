@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

set "PY_CMD="

where python >nul 2>nul
if !errorlevel!==0 (
    python -c "import paramiko" >nul 2>nul
    if !errorlevel!==0 set "PY_CMD=python"
)

if not defined PY_CMD (
    where py >nul 2>nul
    if !errorlevel!==0 (
        py -3 -c "import paramiko" >nul 2>nul
        if !errorlevel!==0 set "PY_CMD=py -3"
    )
)

if not defined PY_CMD (
    where python >nul 2>nul
    if !errorlevel!==0 (
        python -c "import sys" >nul 2>nul
        if !errorlevel!==0 set "PY_CMD=python"
    )
)

if not defined PY_CMD (
    where py >nul 2>nul
    if !errorlevel!==0 (
        py -3 -c "import sys" >nul 2>nul
        if !errorlevel!==0 set "PY_CMD=py -3"
    )
)

if not defined PY_CMD (
    echo [GPU Viewer] 未检测到可用的 Python 3.9+ 环境。
    echo 请先安装 Python 3.9 及以上版本并勾选 "Add Python to PATH"：
    echo https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [GPU Viewer] 使用解释器: %PY_CMD%
%PY_CMD% -c "import paramiko" >nul 2>nul
if errorlevel 1 (
    echo [GPU Viewer] 正在安装依赖 paramiko ...
    %PY_CMD% -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [GPU Viewer] 依赖安装失败，请检查网络连接或手动执行: %PY_CMD% -m pip install -r requirements.txt
        pause
        exit /b 1
    )
)

echo [GPU Viewer] 正在启动本地服务 http://127.0.0.1:8765 ...
echo [GPU Viewer] 浏览器将自动打开；关闭本窗口即可停止服务。
start "" /b %PY_CMD% -c "import time, webbrowser; time.sleep(1.5); webbrowser.open('http://127.0.0.1:8765')"
%PY_CMD% "%~dp0app.py"
if errorlevel 1 (
    echo [GPU Viewer] 服务异常退出。
    pause
    exit /b 1
)
