#!/usr/bin/env bash
# run_all.sh — 交付前一键核对：
#   [1/5] 原测光 metering：全部样例 Icarus 仿真 + 黄金核对（端口/回报时序不变）
#   [2/5] 双波段配对 row_pair：6 组场景 Icarus 仿真 + 33 列逐拍黄金镜像核对
#   [3/5] 原测光两组波形关键窗口交叉对照
#   [4/5] metering.v 的 Yosys -> 4 输入 LUT 综合（无锁存器 / 路径 <=24）
#   [5/5] row_pair.v 的 Yosys -> 4 输入 LUT 综合 + 20 字节像素暂存核对
# 依赖：iverilog、vvp、yosys、berkeley-abc（Debian: apt install iverilog yosys）。
# 若工具装在用户态前缀，先 `source /path/to/eda-env.sh` 或自行把 bin 加入 PATH。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p artifacts

echo "=================================================================="
echo "[1/5] 测光模块 metering：Icarus 仿真 + 黄金核对（6 场景）"
echo "=================================================================="
python3 -I sim/run_check.py 2>&1 | tee artifacts/verification_log.txt

echo
echo "=================================================================="
echo "[2/5] 配对模块 row_pair：6 场景仿真 + 逐拍黄金核对 + 40 条随机 fuzz"
echo "=================================================================="
python3 -I sim/run_pair_check.py 2>&1 | tee artifacts/pair_verification_log.txt
python3 -I sim/pair_fuzz.py 40 2>&1 | tee artifacts/pair_fuzz_log.txt

echo
echo "=================================================================="
echo "[3/5] 测光两组波形关键窗口交叉对照"
echo "=================================================================="
python3 -I scripts/wave_crosscheck.py 2>&1 | tee artifacts/wave_crosscheck_log.txt

echo
echo "=================================================================="
echo "[4/5] Yosys -> 4 输入 LUT 综合与约束核对（metering.v）"
echo "=================================================================="
python3 -I scripts/synth_check.py 2>&1 | tee artifacts/synth_log.txt

echo
echo "=================================================================="
echo "[5/5] Yosys -> 4 输入 LUT 综合 + 20 字节暂存核对（row_pair.v）"
echo "=================================================================="
python3 -I scripts/pair_synth_check.py 2>&1 | tee artifacts/pair_synth_log.txt

echo
echo "全部核对完成。关键产物："
echo "  artifacts/verification_summary.json        （metering 6 场景）"
echo "  artifacts/pair_verification_summary.json    （row_pair 6 场景）"
echo "  artifacts/wave_crosscheck.txt"
echo "  artifacts/synth_report.txt / synth_depth.json"
echo "  artifacts/pair_synth_report.txt / pair_synth_depth.json"
echo "  artifacts/runs/<sample>/trace.csv|wave.vcd"
echo "  artifacts/runs/pair_<sample>/pair_trace.csv|wave.vcd"
