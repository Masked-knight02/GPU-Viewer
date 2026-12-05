#!/bin/bash

cd "$(dirname "$0")" || exit 1

if ! command -v python3 >/dev/null 2>&1; then
    echo "[GPU Viewer] 未检测到 python3，请先安装 Python 3.9+："
    echo "  macOS 可执行: brew install python"
    echo "  或前往官网下载: https://www.python.org/downloads/"
    read -r -p "按回车键退出..." _
    exit 1
fi

if ! python3 -c "import paramiko" >/dev/null 2>&1; then
    echo "[GPU Viewer] 正在检查并安装依赖 (paramiko)..."
    if ! python3 -m pip install -r requirements.txt; then
        echo "[GPU Viewer] 全局 pip 安装失败，尝试用户目录安装 (--user)..."
        if ! python3 -m pip install --user -r requirements.txt; then
            echo "[GPU Viewer] 依赖安装失败（可能受系统 PEP 668 限制）。"
            echo "建议使用虚拟环境启动："
            echo "  python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt && python3 app.py"
            read -r -p "按回车键退出..." _
            exit 1
        fi
    fi
fi

echo "[GPU Viewer] 正在启动本地服务 http://127.0.0.1:8765 ..."
(sleep 1.5 && open "http://127.0.0.1:8765") >/dev/null 2>&1 &
python3 app.py
exit_code=$?
if [ "$exit_code" -ne 0 ]; then
    echo "[GPU Viewer] 服务异常退出 (退出码: $exit_code)。"
    read -r -p "按回车键退出..." _
    exit "$exit_code"
fi
