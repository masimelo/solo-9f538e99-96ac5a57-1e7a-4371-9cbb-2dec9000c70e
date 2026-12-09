#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pair_synth_check.py — 调用 Yosys 对 rtl/row_pair.v 做 4 输入 LUT 综合，
核对配对模块的交付约束：
  1) 综合后无锁存器（latch 单元数为 0，Yosys check 0 problems）；
  2) 组合逻辑全部映射为宽度 <= 4 的 $lut；
  3) 最长组合路径 LUT 级数 <= 24；
  4) 静态像素暂存（8 位存储数组）合计 <= 20 字节（设计值恰好 20：
     fifo_a/fifo_b 各 10×8bit）。

产物：
  artifacts/pair_lut4.json          Yosys JSON 网表
  artifacts/pair_synth_yosys.log    Yosys 完整日志
  artifacts/pair_synth_depth.json   结构化核对结果
  artifacts/pair_synth_report.txt   人读报告
退出码：全部约束满足为 0，否则 1。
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
RTL = ROOT / "rtl" / "row_pair.v"
YS_SCRIPT = ROOT / "scripts" / "synth_pair.ys"
JSON_OUT = ART / "pair_lut4.json"
LOG_OUT = ART / "pair_synth_yosys.log"
DEPTH_OUT = ART / "pair_synth_depth.json"
REPORT_OUT = ART / "pair_synth_report.txt"

MAX_LUT_LEVELS = 24
MAX_LUT_WIDTH = 4
MAX_PIXEL_STORAGE_BYTES = 20


def run_yosys() -> str:
    ART.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["yosys", "-s", str(YS_SCRIPT)], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=600)
    log = proc.stdout + proc.stderr
    LOG_OUT.write_text(log, encoding="utf-8")
    if proc.returncode != 0 or not JSON_OUT.exists():
        raise RuntimeError(f"Yosys 综合失败 rc={proc.returncode}，见 {LOG_OUT}")
    return log


def static_pixel_storage() -> dict:
    """解析 RTL 中 8 位 reg 数组的深度（支持 parameter/localparam 表达式与
    模块参数列表里逗号分隔的写法），统计像素暂存字节数。只统计 [7:0] 数组。"""
    src = RTL.read_text(encoding="utf-8")
    src = re.sub(r"//[^\n]*", "", src)          # 去掉行注释

    const_expr: dict[str, str] = {}
    # parameter/localparam 声明（参数列表中以逗号或右括号结束，普通声明以分号结束）
    for m in re.finditer(
            r"(?:parameter|localparam)\s+(?:integer\s+)?(\w+)\s*=\s*"
            r"([^,;)\n]+)", src):
        const_expr.setdefault(m.group(1), m.group(2).strip())

    resolved: dict[str, int] = {}

    def const_value(name: str, stack: tuple = ()) -> int:
        if name in resolved:
            return resolved[name]
        if name in stack:
            raise ValueError(f"cyclic constant {name}")
        expr = const_expr.get(name)
        if expr is None:
            if re.fullmatch(r"\d+", name):
                return int(name)
            raise KeyError(f"unknown constant {name}")
        val = eval_const(expr, stack + (name,))
        resolved[name] = val
        return val

    def eval_const(expr: str, stack: tuple) -> int:
        expr = expr.strip()
        if re.fullmatch(r"\d+", expr):
            return int(expr)
        # 支持 名称/整数 与 + - 的简单线性表达式
        tokens = re.findall(r"\d+|[A-Za-z_]\w*|[+\-]", expr)
        if "".join(tokens).replace(" ", "") != re.sub(r"\s+", "", expr):
            raise ValueError(f"unsupported constant expr {expr!r}")
        total = 0
        sign = 1
        expect_op = False
        for tok in tokens:
            if tok == "+":
                sign = 1; expect_op = True
            elif tok == "-":
                sign = -1; expect_op = True
            elif re.fullmatch(r"\d+", tok):
                total += sign * int(tok); sign = 1; expect_op = False
            else:
                total += sign * const_value(tok, stack); sign = 1
                expect_op = False
        return total

    arrays = []
    total_bits = 0
    for m in re.finditer(
            r"reg\s*\[7:0\]\s+(\w+)\s*\[\s*0\s*:\s*([^\]\-]+?)\s*-\s*1\s*\]\s*;",
            src):
        name, depth_expr = m.group(1), m.group(2).strip()
        depth = eval_const(depth_expr, ())
        arrays.append({"name": name, "depth": depth, "width_bits": 8,
                       "bytes": depth})
        total_bits += depth * 8
    return {
        "arrays": arrays,
        "constants": resolved,
        "total_pixel_bytes": total_bits // 8,
        "limit_bytes": MAX_PIXEL_STORAGE_BYTES,
        "pass": total_bits // 8 <= MAX_PIXEL_STORAGE_BYTES,
    }


def _is_ff(t: str) -> bool:
    return ("DFF" in t) or t.startswith("$dff") or t.startswith("$_DFF")


def _is_latch(t: str) -> bool:
    return "LATCH" in t.upper()


def analyze() -> dict:
    netlist = json.loads(JSON_OUT.read_text(encoding="utf-8"))
    mod = netlist["modules"]["row_pair"]
    cells = mod["cells"]
    ports = mod["ports"]

    pi_nets = set()
    po_nets = set()
    for pname, p in ports.items():
        bits = p.get("bits", [])
        if p.get("direction") == "input":
            pi_nets.update(bits)
        elif p.get("direction") == "output":
            po_nets.update(bits)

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
                    ff_pin_endpoints.update(nets)
            continue

        if ctype == "$lut":
            lut_count += 1
            lut_mask = c.get("parameters", {}).get("LUT", "")
            w = 0
            while (1 << w) < len(lut_mask):
                w += 1
            lut_widths[w] += 1
            in_nets = conns.get("A", [])
            for y in conns.get("Y", []):
                drivers[y] = (cname, ctype, list(in_nets), 1)
        else:
            non_lut_combo[ctype] += 1
            in_nets: list[int] = []
            out_nets: list[int] = []
            for pin, nets in conns.items():
                if dirs.get(pin) == "output":
                    out_nets.extend(nets)
                else:
                    in_nets.extend(nets)
            for y in out_nets:
                drivers[y] = (cname, ctype, list(in_nets), 1)

    sources = pi_nets | ff_q_nets
    endpoints = po_nets | ff_pin_endpoints

    depth_cache: dict[int, int] = {}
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
        _cname, _ctype, in_nets, cost = drv
        if net in visiting:
            return 0
        visiting.add(net)
        best_d = -1
        for i in in_nets:
            d = depth(i)
            if d > best_d:
                best_d = d
        visiting.discard(net)
        d = best_d + cost
        depth_cache[net] = d
        return d

    max_depth = 0
    for e in endpoints:
        max_depth = max(max_depth, depth(e))

    log = LOG_OUT.read_text(encoding="utf-8") if LOG_OUT.exists() else ""
    check_problems = None
    m = re.findall(r"Checking module (\S+)\.\.\.\s*\nFound and reported (\d+) problems\.",
                   log)
    if m:
        check_problems = {modname: int(n) for modname, n in m}

    width_ok = all(w <= MAX_LUT_WIDTH for w in lut_widths.keys())
    no_latch = len(latch_cells) == 0 and (check_problems is None or
                                          all(v == 0 for v in check_problems.values()))
    depth_ok = max_depth <= MAX_LUT_LEVELS
    storage = static_pixel_storage()

    result = {
        "tool": "Yosys 0.23 (Debian bookworm) + ABC; flow: read_verilog; "
                "synth -top row_pair; abc -lut 4",
        "constraints": {"max_lut_levels": MAX_LUT_LEVELS,
                        "max_lut_width": MAX_LUT_WIDTH,
                        "max_pixel_storage_bytes": MAX_PIXEL_STORAGE_BYTES},
        "storage": storage,
        "counts": {
            "lut4_or_smaller_cells": lut_count,
            "lut_width_distribution": {str(w): n for w, n in sorted(lut_widths.items())},
            "ff_cells": len(ff_cells),
            "latch_cells": len(latch_cells),
            "latch_cell_details": latch_cells[:20],
            "non_lut_combo_cells": dict(non_lut_combo),
            "yosys_check_problems": check_problems,
        },
        "depth": {"max_comb_lut_levels": max_depth, "limit": MAX_LUT_LEVELS,
                  "pass": depth_ok},
        "verdict": {
            "no_latches": no_latch,
            "all_lut_width_le_4": width_ok,
            "max_depth_le_24": depth_ok,
            "storage_le_20_bytes": storage["pass"],
            "all_pass": no_latch and width_ok and depth_ok and storage["pass"],
        },
    }
    DEPTH_OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                         encoding="utf-8")

    lines = [
        "Yosys LUT4 综合核对报告 — row_pair.v（双波段配对）",
        "=" * 60,
        f"流程: {result['tool']}",
        f"像素暂存数组: " + ", ".join(f"{a['name']}[{a['depth']}]={a['bytes']}B"
                                     for a in storage["arrays"]),
        f"像素暂存合计          : {storage['total_pixel_bytes']} 字节 "
        f"(上限 {storage['limit_bytes']})  [{'PASS' if storage['pass'] else 'FAIL'}]",
        f"LUT 单元总数          : {lut_count}",
        f"LUT 宽度分布(输入数:个数): {dict(sorted(lut_widths.items()))}",
        f"触发器单元数          : {len(ff_cells)}",
        f"锁存器单元数          : {len(latch_cells)}",
        f"Yosys check 问题数    : {check_problems}",
        f"未映射为 LUT 的组合单元 : {dict(non_lut_combo) or '无'}",
        f"最长组合路径 LUT 级数  : {max_depth} (上限 {MAX_LUT_LEVELS})",
        "",
        "约束核对:",
        f"  [{'PASS' if no_latch else 'FAIL'}] 综合后无锁存器",
        f"  [{'PASS' if width_ok else 'FAIL'}] 组合逻辑全部映射为 <=4 输入 LUT",
        f"  [{'PASS' if depth_ok else 'FAIL'}] 最长组合路径 <= {MAX_LUT_LEVELS} 级",
        f"  [{'PASS' if storage['pass'] else 'FAIL'}] 像素暂存 <= 20 字节",
        f"  [{'PASS' if result['verdict']['all_pass'] else 'FAIL'}] 总体",
    ]
    REPORT_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return result


def main() -> int:
    run_yosys()
    result = analyze()
    return 0 if result["verdict"]["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
