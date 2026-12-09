#!/usr/bin/env bash
# 本地直接启动 Flask 网页（不使用 Docker）。
# 优先使用系统 PATH 中的 iverilog/yosys；若存在本沙箱的用户态解包工具则自动加入。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -x /home/node/eda-local/usr/bin/iverilog ]; then
  export PATH="/home/node/eda-local/usr/bin:${PATH}"
fi
if [ -d /home/node/pylibs ]; then
  export PYTHONPATH="/home/node/pylibs${PYTHONPATH:+:${PYTHONPATH}}"
fi
export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-8000}"
echo "Starting metering Flask on http://${HOST}:${PORT}  (iverilog: $(command -v iverilog))"
exec python3 webapp/app.py
