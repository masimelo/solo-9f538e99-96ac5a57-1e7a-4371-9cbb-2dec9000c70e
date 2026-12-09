#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
synth_check.py — 调用 Yosys 对 rtl/metering.v 做 4 输入 LUT 综合，
并核对交付约束：
  1) 综合后无锁存器（latch 单元数为 0，Yosys check 0 problems）；
  2) 组合逻辑全部映射为宽度 <= 4 的 $lut（即 4 输入 LUT）；
  3) 最长组合路径的 LUT 级数 <= 24（触发器/主输入为起点，触发器输入/主输出为终点）。

产物：
  artifacts/metering_lut4.json   Yosys JSON 网表
  artifacts/synth_yosys.log     Yosys 完整日志
  artifacts/synth_depth.json    结构化核对结果（含最长路径）
  artifacts/synth_report.txt    人读综合报告

退出码：全部约束满足为 0，否则为 1。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ART = ROOT / "artifacts"
YS_SCRIPT = ROOT / "scripts" / "synth.ys"
JSON_OUT = ART / "metering_lut4.json"
LOG_OUT = ART / "synth_yosys.log"
DEPTH_OUT = ART / "synth_depth.json"
REPORT_OUT = ART / "synth_report.txt"

MAX_LUT_LEVELS = 24
MAX_LUT_WIDTH = 4


def run_yosys() -> str:
    ART.mkdir(parents=True, exist_ok=True)
    cmd = ["yosys", "-s", str(YS_SCRIPT)]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    log = proc.stdout + proc.stderr
    LOG_OUT.write_text(log, encoding="utf-8")
    if proc.returncode != 0 or not JSON_OUT.exists():
        raise RuntimeError(f"Yosys 综合失败 rc={proc.returncode}，见 {LOG_OUT}")
    return log


def _is_ff(t: str) -> bool:
    return ("DFF" in t) or t.startswith("$dff") or t.startswith("$_DFF")


def _is_latch(t: str) -> bool:
    return "LATCH" in t.upper()


def analyze() -> dict:
    netlist = json.loads(JSON_OUT.read_text(encoding="utf-8"))
    # 本设计只有一个顶层模块 metering（flatten 后）
    mod = netlist["modules"]["metering"]
    cells = mod["cells"]
    ports = mod["ports"]

    # 主输入 / 主输出网位（JSON 中连接用整数网号）
    pi_nets = set()
    po_nets = set()
    for pname, p in ports.items():
        bits = p.get("bits", [])
        if p.get("direction") == "input":
            pi_nets.update(bits)
        elif p.get("direction") == "output":
            po_nets.update(bits)

    # drivers[net] = (cell_name, cell_type, input_nets, lut_cost)
    drivers: dict[int, tuple] = {}
    ff_q_nets = set()
    ff_pin_endpoints = set()
    latch_cells = []
    ff_cells = []
    lut_widths = Counter()
    lut_count = 0
    non_lut_combo = Counter()

    for cname, c in cells.items():
        ctype = c["type"]
        conns = c.get("connections", {})
        dirs = c.get("port_directions", {})

        if _is_latch(ctype):
            latch_cells.append({"name": cname, "type": ctype})
        if _is_ff(ctype):
            ff_cells.append({"name": cname, "type": ctype})
            for pin, nets in conns.items():
                d = dirs.get(pin, "")
                if d == "output" or pin == "Q":
                    ff_q_nets.update(nets)
                elif pin != "C" and d == "input":
                    # D / E / R 等时序单元输入都是组合路径终点
                    ff_pin_endpoints.update(nets)
            continue

        if ctype == "$lut":
            lut_count += 1
            lut_mask = c.get("parameters", {}).get("LUT", "")
            # LUT 参数为二进制掩码字符串，长度 = 2^width
            w = 0
            while (1 << w) < len(lut_mask):
                w += 1
            lut_widths[w] += 1
            in_nets = conns.get("A", [])
            y_nets = conns.get("Y", [])
            for y in y_nets:
                drivers[y] = (cname, ctype, list(in_nets), 1)
        else:
            non_lut_combo[ctype] += 1
            in_nets = []
            out_nets = []
            for pin, nets in conns.items():
                if dirs.get(pin) == "output":
                    out_nets.extend(nets)
                else:
                    in_nets.extend(nets)
            for y in out_nets:
                drivers[y] = (cname, ctype, list(in_nets), 1)

    sources = pi_nets | ff_q_nets
    endpoints = po_nets | ff_pin_endpoints

    # 记忆化最长 LUT 级数
    depth_cache: dict[int, int] = {}
    parent_cache: dict[int, tuple] = {}
    visiting: set[int] = set()

    def depth(net: int) -> int:
        if net in sources:
            return 0
        if net in depth_cache:
            return depth_cache[net]
        drv = drivers.get(net)
        if drv is None:
            depth_cache[net] = 0
            return 0
        cname, ctype, in_nets, cost = drv
        if net in visiting:
            return 0  # 理论上组合无环；兜底
        visiting.add(net)
        best_in = -1
        best_d = -1
        for i in in_nets:
            d = depth(i)
            if d > best_d:
                best_d = d
                best_in = i
        visiting.discard(net)
        d = best_d + cost
        depth_cache[net] = d
        parent_cache[net] = (best_in, cname, ctype, d)
        return d

    max_depth = 0
    worst_endpoint = None
    for e in endpoints:
        d = depth(e)
        if d > max_depth:
            max_depth = d
            worst_endpoint = e

    # 重建最长路径上的 LUT 单元序列（从终点回溯到源）
    path_cells = []
    cur = worst_endpoint
    guard = 0
    while cur is not None and cur not in sources and guard < 100000:
        guard += 1
        info = parent_cache.get(cur)
        if info is None:
            break
        in_net, cname, ctype, d = info
        path_cells.append({"net": cur, "cell": cname, "type": ctype, "depth_here": d})
        cur = in_net
    path_cells.reverse()

    log = LOG_OUT.read_text(encoding="utf-8") if LOG_OUT.exists() else ""
    check_problems = None
    m = re.findall(r"Checking module (\S+)\.\.\.\s*\nFound and reported (\d+) problems\.", log)
    if m:
        check_problems = {modname: int(n) for modname, n in m}
    latch_log_warn = len(re.findall(r"(?i)latch", log))

    width_ok = all(w <= MAX_LUT_WIDTH for w in lut_widths.keys())
    no_latch = len(latch_cells) == 0 and (check_problems is None or
                                          all(v == 0 for v in check_problems.values()))
    depth_ok = max_depth <= MAX_LUT_LEVELS

    result = {
        "tool": "Yosys 0.23 (Debian bookworm package) + ABC; flow: read_verilog; synth -top metering; abc -lut 4",
        "constraints": {"max_lut_levels": MAX_LUT_LEVELS, "max_lut_width": MAX_LUT_WIDTH},
        "counts": {
            "lut4_or_smaller_cells": lut_count,
            "lut_width_distribution": {str(w): n for w, n in sorted(lut_widths.items())},
            "ff_cells": len(ff_cells),
            "latch_cells": len(latch_cells),
            "latch_cell_details": latch_cells[:20],
            "non_lut_combo_cells": dict(non_lut_combo),
            "yosys_check_problems": check_problems,
            "latch_mentions_in_log": latch_log_warn,
        },
        "depth": {
            "max_comb_lut_levels": max_depth,
            "limit": MAX_LUT_LEVELS,
            "pass": depth_ok,
            "worst_endpoint_net": worst_endpoint,
            "worst_path_lut_count": len(path_cells),
            "worst_path_cells": path_cells,
        },
        "verdict": {
            "no_latches": no_latch,
            "all_lut_width_le_4": width_ok,
            "max_depth_le_24": depth_ok,
            "all_pass": no_latch and width_ok and depth_ok and not non_lut_combo,
        },
    }
    DEPTH_OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = []
    lines.append("Yosys LUT4 综合核对报告 — metering.v")
    lines.append("=" * 56)
    lines.append(f"流程: {result['tool']}")
    lines.append(f"LUT 单元总数            : {lut_count}")
    lines.append(f"LUT 宽度分布(输入数:个数): {dict(sorted(lut_widths.items()))}")
    lines.append(f"触发器单元数            : {len(ff_cells)}")
    lines.append(f"锁存器单元数            : {len(latch_cells)}")
    lines.append(f"Yosys check 问题数      : {check_problems}")
    lines.append(f"未映射为 LUT 的组合单元 : {dict(non_lut_combo) or '无'}")
    lines.append(f"最长组合路径 LUT 级数  : {max_depth} (上限 {MAX_LUT_LEVELS})")
    lines.append(f"最长路径经过 LUT 数     : {len(path_cells)}")
    lines.append("")
    lines.append("约束核对:")
    lines.append(f"  [{'PASS' if no_latch else 'FAIL'}] 综合后无锁存器")
    lines.append(f"  [{'PASS' if width_ok else 'FAIL'}] 组合逻辑全部映射为 <=4 输入 LUT")
    lines.append(f"  [{'PASS' if depth_ok else 'FAIL'}] 最长组合路径 <= {MAX_LUT_LEVELS} 级")
    lines.append(f"  [{'PASS' if result['verdict']['all_pass'] else 'FAIL'}] 总体")
    lines.append("")
    lines.append("最长路径单元序列（从起点到终点，节选前 24 个）:")
    for idx, pc in enumerate(path_cells[:24]):
        lines.append(f"  {idx+1:02d}. {pc['type']:8s} net={pc['net']} cell={pc['cell']}")
    REPORT_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return result


def main() -> int:
    run_yosys()
    result = analyze()
    return 0 if result["verdict"]["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
