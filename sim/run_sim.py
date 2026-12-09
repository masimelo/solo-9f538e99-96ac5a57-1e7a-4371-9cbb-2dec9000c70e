#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_sim.py — 调用 Icarus Verilog 编译/运行 tb_trace.v，解析 trace.csv，
并用 sim/vectors.py 的协议级黄金模型逐拍核对。

Flask 网页与 scripts/run_all.sh 都复用本模块。
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # 以包方式被 webapp 导入
    from .vectors import (
        Scenario, get_scenario, quantile_bins, REPORT_LATENCY, WEB_SAMPLES,
        sample_meta,
    )
except ImportError:  # 直接在 sim/ 目录下脚本方式运行
    from vectors import (  # type: ignore
        Scenario, get_scenario, quantile_bins, REPORT_LATENCY, WEB_SAMPLES,
        sample_meta,
    )

ROOT = Path(__file__).resolve().parent.parent
RTL = ROOT / "rtl" / "metering.v"
TB = ROOT / "sim" / "tb_trace.v"

# 网页仿真运行目录中的 VCD 注册表（run_id -> wave.vcd 路径）
VCD_REGISTRY: Dict[str, str] = {}


def _tool(name: str) -> str:
    env_name = name.upper().replace("-", "_") + "_BIN"
    exe = os.environ.get(env_name) or shutil.which(name)
    if not exe:
        # 本地用户态解包的工具链兜底（若存在）
        candidate = Path("/home/node/eda-local/usr/bin") / name
        if candidate.exists():
            return str(candidate)
    if not exe:
        raise RuntimeError(f"找不到 {name}，请先安装 Icarus Verilog 或设置 {env_name}")
    return exe


def _write_inputs(sc: Scenario, run_dir: Path) -> None:
    (run_dir / "inputs.hex").write_text(
        "".join("%03X\n" % (w & 0x3FF) for w in sc.words), encoding="ascii")
    (run_dir / "cycles.txt").write_text(f"{sc.cycles}\n", encoding="ascii")


def _parse_trace(run_dir: Path) -> List[Dict[str, int]]:
    path = run_dir / "trace.csv"
    if not path.exists():
        raise RuntimeError("仿真未产生 trace.csv")
    rows: List[Dict[str, int]] = []
    with path.open(newline="", encoding="utf-8") as f:
        for rec in csv.DictReader(f):
            rows.append({k: int(v) for k, v in rec.items()})
    return rows


def check_trace(sc: Scenario, rows: List[Dict[str, int]]) -> Dict[str, Any]:
    """对 trace 做完整性质核对，返回逐项结果。"""
    items: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        items.append({"name": name, "ok": bool(ok), "detail": detail})

    # 1) 行数与逐拍输入对齐
    add("trace 拍数等于样例拍数", len(rows) == sc.cycles,
        f"trace={len(rows)} expected={sc.cycles}")
    mism: List[int] = []
    for k, row in enumerate(rows):
        w = sc.words[k]
        exp_rst = (w >> 9) & 1
        exp_sof = (w >> 8) & 1
        exp_px = w & 0xFF
        if (row.get("cycle") != k or row.get("rst") != exp_rst or
                row.get("sof") != exp_sof or row.get("pixel") != exp_px):
            mism.append(k)
    add("trace 输入与向量逐拍一致", not mism,
        f"不一致拍: {mism[:12]}" + (" ..." if len(mism) > 12 else ""))

    # 2) 回报脉冲：每拍最多一个，且为单拍脉冲
    valid_rows = [r for r in rows if r.get("report_valid") == 1]
    consecutive = [valid_rows[i]["cycle"] for i in range(1, len(valid_rows))
                   if valid_rows[i]["cycle"] == valid_rows[i - 1]["cycle"] + 1]
    add("report_valid 均为单拍脉冲且无连续拉高", not consecutive,
        f"连续脉冲拍: {consecutive[:10]}")

    observed = [{
        "cycle": r["cycle"],
        "row": r["report_row"],
        "bin128": r["report_bin128"],
        "bin244": r["report_bin244"],
    } for r in valid_rows]

    # 3) 与黄金期望逐条精确比对（周期/行号/两档）
    exp_compare = [{
        "cycle": e["report_cycle"], "row": e["row_id"],
        "bin128": e["bin128"], "bin244": e["bin244"],
    } for e in sc.expected_reports]
    add("回报条数与黄金模型一致", len(observed) == len(exp_compare),
        f"observed={len(observed)} expected={len(exp_compare)}")
    exact_match = observed == exp_compare
    add("回报周期/行号/档位与黄金模型完全一致", exact_match,
        json.dumps({"observed": observed, "expected": exp_compare}, ensure_ascii=False))

    # 4) 每条回报的延迟约束与固定延迟
    for e in sc.expected_reports:
        lat = e["report_cycle"] - e["end_cycle"]
        add(f"第{e['row_id']}行回报延迟 {lat} 拍 <= 8", 1 <= lat <= 8,
            f"end={e['end_cycle']} report={e['report_cycle']} latency={lat}")
        add(f"第{e['row_id']}行固定延迟等于设计值 {REPORT_LATENCY}",
            lat == REPORT_LATENCY, f"latency={lat}")
        # 独立重算档位
        row_spec = next((r for r in sc.rows
                         if r.row_id == e["row_id"] and r.epoch == e["epoch"]), None)
        if row_spec is not None:
            b = quantile_bins(row_spec.pixels)
            add(f"第{e['row_id']}行档位独立重算正确 (b128={b[0]},b244={b[1]})",
                b == (e["bin128"], e["bin244"]),
                f"recompute={b} expected=({e['bin128']},{e['bin244']})")

    # 5) 复位语义：复位段之后行号从 1 重新开始；复位窗口内的行不得回报
    reset_cycles = set()
    for a, z in sc.reset_segments:
        reset_cycles.update(range(a, z + 1))
    bad_reset_report = [o for o in observed if o["cycle"] in reset_cycles]
    add("复位拍上不产生回报", not bad_reset_report,
        f"违例回报: {bad_reset_report}")
    # 每个复位段之后出现的第一条回报行号应为该复位域内的 1（若有恢复行）
    for seg_i, (a, z) in enumerate(sc.reset_segments):
        later = [o for o in observed if o["cycle"] > z]
        if later:
            first = min(later, key=lambda o: o["cycle"])
            # 初始复位段（样例开头）后第一行 id=1；中途复位后新域第一行也是 1
            add(f"复位段#{seg_i} (拍{a}..{z}) 后首个回报行号为 1",
                first["row"] == 1, f"first_report={first}")

    # 6) 连续行样例的关键性质：首行末像素改变至少一个分位档
    if sc.pivotal:
        p = sc.pivotal
        add("首行末像素计入后至少改变一个分位档", p["ok"],
            f"without=({p['bin128_without_last']},{p['bin244_without_last']}) "
            f"with=({p['bin128_with_last']},{p['bin244_with_last']}) "
            f"changed={p['changed_bins']}")

    return {
        "pass": all(i["ok"] for i in items),
        "items": items,
        "observed_reports": observed,
        # 完整黄金回报（含 start/end/report 周期、epoch、row_id），供网页表格/波形使用
        "expected_reports": sc.expected_reports,
        "expected_compare": exp_compare,
        # 仅连续行样例有关键末像素性质；其余场景为 None，避免前端误渲染
        "pivotal": sc.pivotal or None,
    }


def run_scenario(name: str, run_dir: Optional[Path] = None,
                 keep_dir: bool = False) -> Dict[str, Any]:
    sc = get_scenario(name)
    own_dir = run_dir is None
    if run_dir is None:
        run_dir = Path(tempfile.mkdtemp(prefix=f"metering_{name}_"))
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    _write_inputs(sc, run_dir)

    iverilog = _tool("iverilog")
    vvp = _tool("vvp")
    compile_cmd = [iverilog, "-g2001", "-Wall", "-o",
                   str(run_dir / "sim.vvp"), str(RTL), str(TB)]
    cp = subprocess.run(compile_cmd, cwd=str(run_dir),
                       capture_output=True, text=True, timeout=120)
    compile_log = cp.stdout + cp.stderr
    if cp.returncode != 0:
        raise RuntimeError(f"iverilog 编译失败:\n{compile_log}")

    sp = subprocess.run([vvp, "sim.vvp"], cwd=str(run_dir),
                        capture_output=True, text=True, timeout=180)
    sim_log = sp.stdout + sp.stderr
    if "TB_TRACE_DONE" not in sim_log:
        raise RuntimeError(f"vvp 未正常完成:\n{sim_log}")

    rows = _parse_trace(run_dir)
    verdict = check_trace(sc, rows)

    result = {
        "name": sc.name,
        "title": sc.title,
        "description": sc.description,
        "cycles": sc.cycles,
        "trace": rows,
        "check": verdict,
        "sim_log": sim_log.strip(),
        "compile_log": compile_log.strip(),
        "vcd_exists": (run_dir / "wave.vcd").exists(),
        "run_dir": str(run_dir) if keep_dir or own_dir else str(run_dir),
    }
    if own_dir:
        rid = uuid.uuid4().hex[:12]
        VCD_REGISTRY[rid] = str(run_dir / "wave.vcd")
        result["run_id"] = rid
    return result


def run_sample(name: str) -> Dict[str, Any]:
    """供 Flask 调用：每次在独立临时目录仿真并登记 VCD。"""
    if name not in WEB_SAMPLES:
        raise KeyError(f"网页只开放样例 {WEB_SAMPLES}，收到 {name!r}")
    return run_scenario(name)


def web_samples_meta() -> List[Dict[str, Any]]:
    return sample_meta()
