#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_pair_sim.py — 调用 Icarus Verilog 编译/运行 sim/tb_pair.v + rtl/row_pair.v，
解析 pair_trace.csv，并用 sim/pair_vectors.py 的逐拍黄金参考模型做整行核对。

Flask 配对网页（webapp/app.py 的 /api/pair/*）与 scripts/run_all.sh、
sim/run_pair_check.py 都复用本模块。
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
    from .pair_vectors import (
        PairScenario, get_pair_scenario, PairReference, extract_events,
        pack_word, unpack_word, WEB_PAIR_SAMPLES, pair_sample_meta,
        ROW_LEN, SKEW_MAX, OUT_DELAY, ALARM_DELAY, FIFO_DEPTH,
        MISS_A, MISS_B, TRACE_KEYS,
    )
except ImportError:  # 直接在 sim/ 目录下脚本方式运行
    from pair_vectors import (  # type: ignore
        PairScenario, get_pair_scenario, PairReference, extract_events,
        pack_word, unpack_word, WEB_PAIR_SAMPLES, pair_sample_meta,
        ROW_LEN, SKEW_MAX, OUT_DELAY, ALARM_DELAY, FIFO_DEPTH,
        MISS_A, MISS_B, TRACE_KEYS,
    )

ROOT = Path(__file__).resolve().parent.parent
RTL = ROOT / "rtl" / "row_pair.v"
TB = ROOT / "sim" / "tb_pair.v"

# 网页仿真运行目录中的 VCD 注册表（run_id -> wave.vcd 路径）
PAIR_VCD_REGISTRY: Dict[str, str] = {}


def _tool(name: str) -> str:
    env_name = name.upper().replace("-", "_") + "_BIN"
    exe = os.environ.get(env_name) or shutil.which(name)
    if not exe:
        candidate = Path("/home/node/eda-local/usr/bin") / name
        if candidate.exists():
            return str(candidate)
    if not exe:
        raise RuntimeError(f"找不到 {name}，请先安装 Icarus Verilog 或设置 {env_name}")
    return exe


def _write_inputs(sc: PairScenario, run_dir: Path) -> None:
    (run_dir / "pair_inputs.hex").write_text(
        "".join("%013X\n" % (w & ((1 << 51) - 1)) for w in sc.words),
        encoding="ascii")
    (run_dir / "pair_cycles.txt").write_text(f"{sc.cycles}\n", encoding="ascii")


def _parse_trace(run_dir: Path) -> List[Dict[str, int]]:
    path = run_dir / "pair_trace.csv"
    if not path.exists():
        raise RuntimeError("仿真未产生 pair_trace.csv")
    rows: List[Dict[str, int]] = []
    with path.open(newline="", encoding="utf-8") as f:
        for rec in csv.DictReader(f):
            rows.append({k: int(v) for k, v in rec.items()})
    return rows


def _group_from_trace(rows: List[Dict[str, int]]) -> List[Dict[str, Any]]:
    groups: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for r in rows:
        if r["pair_valid"] == 1:
            if cur is None or r["pair_row"] != cur["row"] or \
                    r["pair_col"] != cur["count"]:
                if cur is not None:
                    groups.append(cur)
                cur = {"row": r["pair_row"], "start_cycle": r["cycle"],
                       "end_cycle": r["cycle"], "count": 1,
                       "cols_ok": True, "col_errors": []}
            else:
                cur["end_cycle"] = r["cycle"]
                cur["count"] += 1
            if r["pair_col"] != cur["count"] - 1:
                cur["cols_ok"] = False
                cur["col_errors"].append(r["cycle"])
        elif cur is not None:
            groups.append(cur)
            cur = None
    if cur is not None:
        groups.append(cur)
    return groups


def _alarms_from_trace(rows: List[Dict[str, int]]) -> List[Dict[str, int]]:
    return [{"cycle": r["cycle"], "row": r["alarm_row"], "miss": r["alarm_miss"]}
            for r in rows if r["alarm_valid"] == 1]


def validate_scenario_protocol(sc: PairScenario, add) -> None:
    """对向量调度本身做协议界检查（不依赖 RTL）。"""
    prev_earliest: Optional[int] = None
    for p in sc.placements:
        if p.kind == "both":
            add(f"行{p.row_id} 两路错位 {p.skew} <= {SKEW_MAX}",
                0 <= p.skew <= SKEW_MAX, f"skew={p.skew}")
            add(f"行{p.row_id} 较晚行首 L={p.latest} 与较早 E={p.earliest} 差 {p.skew}",
                p.latest - p.earliest == p.skew)
        if prev_earliest is not None:
            gap = p.earliest - prev_earliest
            add(f"相邻行(行{p.row_id})最早行首间隔 {gap} >= {ROW_LEN}",
                gap >= ROW_LEN, f"prev={prev_earliest} cur={p.earliest}")
        prev_earliest = p.earliest
    # 每路自身行首间隔 >= 256（由 plan_placements 保证，这里再核渲染向量）。
    # 跨同步复位边界的相邻行首不适用：复位作废了半成品/未发完的旧行，
    # 复位释放后等新行首重新开始（与 baseline mid_reset 场景同一约定）。
    reset_cycles = set()
    for a, z in sc.reset_segments:
        reset_cycles.update(range(a, z + 1))
    for ch, sof_key, row_key in (("A", "a_sof", "a_row"), ("B", "b_sof", "b_row")):
        starts = [(c, r[row_key]) for c, r in enumerate(
            (unpack_word(w) for w in sc.words)) if r[sof_key] == 1]
        for (c0, id0), (c1, id1) in zip(starts, starts[1:]):
            if any(k in reset_cycles for k in range(c0, c1 + 1)):
                add(f"通道{ch} 行{id0}->行{id1} 跨复位边界（@{c0}->{c1}），"
                    f"旧行已作废、不检查 256 间隔", True,
                    f"reset={sorted(k for k in reset_cycles if c0 <= k <= c1)}")
            else:
                add(f"通道{ch} 行{id0}->行{id1} 行首间隔 {c1-c0} >= {ROW_LEN}",
                    c1 - c0 >= ROW_LEN, f"{c0}->{c1}")


def check_pair_trace(sc: PairScenario, rows: List[Dict[str, int]]) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        items.append({"name": name, "ok": bool(ok), "detail": detail})

    # 1) 拍数与逐拍输入对齐
    add("trace 拍数等于样例拍数", len(rows) == sc.cycles,
        f"trace={len(rows)} expected={sc.cycles}")
    mism: List[int] = []
    for k, row in enumerate(rows):
        q = unpack_word(sc.words[k])
        if row.get("cycle") != k or any(row.get(key) != q[key] for key in
                                        ("rst", "a_sof", "a_row", "a_pix",
                                         "b_sof", "b_row", "b_pix")):
            mism.append(k)
    add("trace 两路输入与向量逐拍一致", not mism,
        f"不一致拍: {mism[:12]}" + (" ..." if len(mism) > 12 else ""))

    # 2) 逐拍与黄金参考模型整行比对（输出 + 内部状态）
    ref_rows = PairReference(sc.words).run()
    assert len(ref_rows) == len(rows)
    col_mismatch: Dict[str, List[int]] = {}
    for k, (actual, expect) in enumerate(zip(rows, ref_rows)):
        for key in TRACE_KEYS:
            if actual.get(key) != expect[key]:
                col_mismatch.setdefault(key, []).append(k)
    if not col_mismatch:
        add("RTL 与逐拍黄金模型完全一致（31 列含内部状态）", True,
            f"{len(rows)} 拍 × {len(TRACE_KEYS)} 列")
    else:
        detail = json.dumps(
            {k: v[:10] for k, v in list(col_mismatch.items())[:8]},
            ensure_ascii=False)
        add("RTL 与逐拍黄金模型完全一致（31 列含内部状态）", False, detail)

    # 3) 协议调度界
    validate_scenario_protocol(sc, add)

    # 4) 像素对分组：条数/连续性/列序/时序/像素值
    obs_groups = _group_from_trace(rows)
    obs_alarms = _alarms_from_trace(rows)
    ev = extract_events(ref_rows)
    exp_groups = ev["groups"]
    exp_alarms = ev["alarms"]

    full_groups = [g for g in obs_groups if g["count"] == ROW_LEN]
    add("完整像素对组均为连续 256 对且列号 0..255",
        all(g["count"] == ROW_LEN and g["cols_ok"] for g in obs_groups
            if g["count"] == ROW_LEN),
        json.dumps([{k: g[k] for k in ("row", "start_cycle", "end_cycle", "count")}
                    for g in obs_groups], ensure_ascii=False))

    # 与参考事件逐条比对（周期/行号/对数）
    obs_cmp = [{"row": g["row"], "start_cycle": g["start_cycle"],
                "end_cycle": g["end_cycle"], "count": g["count"]} for g in obs_groups]
    exp_cmp = [{"row": g["row"], "start_cycle": g["start_cycle"],
                "end_cycle": g["end_cycle"], "count": g["count"]} for g in exp_groups]
    add("像素对分组与黄金模型逐条一致", obs_cmp == exp_cmp,
        json.dumps({"observed": obs_cmp, "expected": exp_cmp}, ensure_ascii=False))

    # 5) 对每个规划的完整配对行核对：首对周期 = 较晚行首 + 2，像素逐列等于源数据
    plan_by_row = {p.row_id: p for p in sc.placements}
    for g in full_groups:
        p = plan_by_row.get(g["row"])
        if p is None or p.kind != "both":
            continue  # 复位截断的故事行不在 placements 中
        expect_start = p.latest + OUT_DELAY
        add(f"行{g['row']} 首对在较晚行首 L={p.latest} 后第 {OUT_DELAY} 拍 "
            f"(@{expect_start})", g["start_cycle"] == expect_start,
            f"actual_start={g['start_cycle']}")
        add(f"行{g['row']} 末对 @{g['end_cycle']} = L+{OUT_DELAY + ROW_LEN - 1}",
            g["end_cycle"] == p.latest + OUT_DELAY + ROW_LEN - 1)
        # 逐列像素核对（从 trace 直接取）
        pix_bad: List[int] = []
        for c in range(ROW_LEN):
            r = rows[g["start_cycle"] + c]
            if r["pair_col"] != c or r["pair_row"] != g["row"] or \
                    r["pair_a"] != p.a_pix[c] or r["pair_b"] != p.b_pix[c]:
                pix_bad.append(c)
        add(f"行{g['row']} 256 对像素按列与两路源数据精确一致（错位已对齐）",
            not pix_bad, f"错误列: {pix_bad[:12]}")

    # 6) 缺行告警：与参考一致；周期 = 先到行首 + 9；miss 编码正确；单拍
    add("告警条数与黄金模型一致", len(obs_alarms) == len(exp_alarms),
        f"observed={obs_alarms} expected={exp_alarms}")
    add("告警周期/行号/缺失通道与黄金模型完全一致",
        obs_alarms == exp_alarms,
        json.dumps({"observed": obs_alarms, "expected": exp_alarms},
                   ensure_ascii=False))
    alarm_cycles = [a["cycle"] for a in obs_alarms]
    add("所有告警均为单拍脉冲", len(alarm_cycles) == len(set(alarm_cycles)) and
        all(rows[a["cycle"]]["alarm_valid"] == 1 and
            (a["cycle"] + 1 >= len(rows) or rows[a["cycle"] + 1]["alarm_valid"] == 0)
            for a in obs_alarms),
        f"alarms={obs_alarms}")
    # 对规划中的单通道行核对 E+9 与 miss 编码
    for p in sc.placements:
        if p.kind == "A":   # 只有 A -> 缺 B -> MISS_B=2
            e = p.a_start
            a = next((x for x in obs_alarms if x["row"] == p.row_id), None)
            add(f"行{p.row_id} 仅 A 到达：告警 @{e + ALARM_DELAY} 且 miss=2(B缺)",
                a is not None and a["cycle"] == e + ALARM_DELAY and a["miss"] == MISS_B,
                f"E={e} alarm={a}")
        elif p.kind == "B":  # 只有 B -> 缺 A -> MISS_A=1
            e = p.b_start
            a = next((x for x in obs_alarms if x["row"] == p.row_id), None)
            add(f"行{p.row_id} 仅 B 到达：告警 @{e + ALARM_DELAY} 且 miss=1(A缺)",
                a is not None and a["cycle"] == e + ALARM_DELAY and a["miss"] == MISS_A,
                f"E={e} alarm={a}")

    # 7) 复位语义：rst 拍上不得有 pair/alarm 输出；复位段之后状态由参考比对覆盖
    reset_cycles = set()
    for a, z in sc.reset_segments:
        reset_cycles.update(range(a, z + 1))
    bad_rst_out = [r["cycle"] for r in rows
                   if r["cycle"] in reset_cycles and
                   (r["pair_valid"] == 1 or r["alarm_valid"] == 1)]
    # 注意：复位段内输入向量的 rst=1，RTL 同步复位当沿即清输出，故应为 0
    add("同步复位拍上像素对/告警输出均为 0（未发对与告警作废）",
        not bad_rst_out, f"违例拍: {bad_rst_out[:12]}")

    # 8) 存储预算的 RTL 静态事实（综合脚本另有网表核对）
    add(f"像素暂存 = 2 × {FIFO_DEPTH} 字节 FIFO = {2 * FIFO_DEPTH} 字节 <= 20",
        2 * FIFO_DEPTH <= 20, f"FIFO_DEPTH={FIFO_DEPTH}")

    return {
        "pass": all(i["ok"] for i in items),
        "items": items,
        "observed_groups": obs_groups,
        "observed_alarms": obs_alarms,
        "expected_groups": exp_groups,
        "expected_alarms": exp_alarms,
        "reference_rows": ref_rows,
    }


def run_pair_scenario(name: str, run_dir: Optional[Path] = None,
                      keep_dir: bool = False) -> Dict[str, Any]:
    sc = get_pair_scenario(name)
    own_dir = run_dir is None
    if run_dir is None:
        run_dir = Path(tempfile.mkdtemp(prefix=f"row_pair_{name}_"))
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
    # -Wall 的 warning 也保留在日志里供排查，但不致命

    sp = subprocess.run([vvp, "sim.vvp"], cwd=str(run_dir),
                        capture_output=True, text=True, timeout=240)
    sim_log = sp.stdout + sp.stderr
    if "TB_PAIR_DONE" not in sim_log:
        raise RuntimeError(f"vvp 未正常完成:\n{sim_log}")

    rows = _parse_trace(run_dir)
    verdict = check_pair_trace(sc, rows)

    result = {
        "name": sc.name,
        "title": sc.title,
        "description": sc.description,
        "features": sc.features,
        "cycles": sc.cycles,
        "trace": rows,
        "check": verdict,
        "sim_log": sim_log.strip(),
        "compile_log": compile_log.strip(),
        "vcd_exists": (run_dir / "wave.vcd").exists(),
        "run_dir": str(run_dir),
    }
    if own_dir:
        rid = uuid.uuid4().hex[:12]
        PAIR_VCD_REGISTRY[rid] = str(run_dir / "wave.vcd")
        result["run_id"] = rid
    return result


def run_pair_sample(name: str) -> Dict[str, Any]:
    """供 Flask 调用：每次在独立临时目录仿真并登记 VCD。"""
    if name not in WEB_PAIR_SAMPLES:
        raise KeyError(f"网页只开放配对样例 {WEB_PAIR_SAMPLES}，收到 {name!r}")
    return run_pair_scenario(name)


def pair_web_samples_meta() -> List[Dict[str, Any]]:
    return pair_sample_meta()
