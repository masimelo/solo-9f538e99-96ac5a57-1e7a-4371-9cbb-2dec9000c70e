#!/usr/bin/env bash
# run_all.sh — 交付前一键核对：
#   1) 全部样例 Icarus Verilog 仿真 + Python 黄金模型核对
#   2) 两组波形关键窗口交叉对照
#   3) Yosys 映射 4 输入 LUT，核对无锁存器 / 最长组合路径 <=24 级
# 依赖：iverilog、vvp、yosys（Debian: apt install iverilog yosys）。
# 若工具装在用户态前缀，先 `source /path/to/eda-env.sh` 或自行把 bin 加入 PATH。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
mkdir -p artifacts

echo "=================================================================="
echo "[1/3] Icarus Verilog 仿真 + 黄金核对（连续行 / 行中复位 / 自检场景）"
echo "=================================================================="
python3 -I sim/run_check.py 2>&1 | tee artifacts/verification_log.txt

echo
echo "=================================================================="
echo "[2/3] 两组波形关键窗口交叉对照"
echo "=================================================================="
python3 -I scripts/wave_crosscheck.py 2>&1 | tee artifacts/wave_crosscheck_log.txt

echo
echo "=================================================================="
echo "[3/3] Yosys -> 4 输入 LUT 综合与约束核对"
echo "=================================================================="
python3 -I scripts/synth_check.py 2>&1 | tee artifacts/synth_log.txt

echo
echo "全部核对完成。关键产物："
echo "  artifacts/verification_summary.json"
echo "  artifacts/wave_crosscheck.txt"
echo "  artifacts/synth_report.txt"
echo "  artifacts/synth_depth.json"
echo "  artifacts/runs/<sample>/wave.vcd"
