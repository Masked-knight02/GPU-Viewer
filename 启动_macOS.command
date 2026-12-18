#!/bin/bash

set -e
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
    osascript -e 'display alert "GPU Viewer" message "未检测到 Python 3，请先安装 Python 3.9 或更新版本。"'
    exit 1
fi

if [ ! -x .venv/bin/python ]; then
    echo "[GPU Viewer] 正在创建 Python 虚拟环境..."
    python3 -m venv .venv
fi

if ! .venv/bin/python -c "import paramiko" >/dev/null 2>&1; then
    echo "[GPU Viewer] 正在安装依赖..."
    .venv/bin/python -m pip install -r requirements.txt || {
        osascript -e 'display alert "GPU Viewer" message "依赖安装失败，请检查网络连接后重试。"'
        exit 1
    }
fi

if curl --silent --fail http://127.0.0.1:8765/api/health >/dev/null 2>&1; then
    open http://127.0.0.1:8765
    exit 0
fi

echo "[GPU Viewer] 正在启动，请勿关闭此窗口。"
(.venv/bin/python app.py) &
server_pid=$!

for attempt in $(seq 1 40); do
    if curl --silent --fail http://127.0.0.1:8765/api/health >/dev/null 2>&1; then
        open http://127.0.0.1:8765
        wait "$server_pid"
        exit $?
    fi
    if ! kill -0 "$server_pid" 2>/dev/null; then
        wait "$server_pid"
        exit $?
    fi
    sleep 0.25
done

kill "$server_pid" 2>/dev/null || true
osascript -e 'display alert "GPU Viewer" message "启动超时，请检查终端输出。"'
exit 1
