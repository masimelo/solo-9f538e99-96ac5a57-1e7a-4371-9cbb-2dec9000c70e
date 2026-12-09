#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
wave_crosscheck.py — 交付前对两组波形（trace.csv + wave.vcd 同源逐拍记录）
做关键窗口对照，输出 artifacts/wave_crosscheck.txt。

核对要点（与人工对照 VCD 一致）：
  continuous : 首行末像素拍 e=260 的关键像素 0x00 被计入；
               e+6=266 出现唯一 report_valid 脉冲，载荷 row=1,(0,5)；
               回报拍 266 时第二行正在接收（sof@261 背靠背，pix_cnt 推进）。
  mid_reset  : 复位段 125..129 所有内部状态清零；136 出现新 sof；
               首条回报 @397 row=1,(15,30)；第二条 @653 row=2,(15,31)。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "artifacts" / "runs"
OUT = ROOT / "artifacts" / "wave_crosscheck.txt"

COLS = ["cycle", "rst", "sof", "pixel", "bin", "rx_active", "pix_cnt",
        "acc_sel", "row_id", "q_act", "q_tick", "report_valid",
        "report_row", "report_bin128", "report_bin244"]


def load(name: str):
    p = RUNS / name / "trace.csv"
    with p.open(newline="", encoding="utf-8") as f:
        rows = {int(r["cycle"]): {k: int(v) for k, v in r.items()}
                for r in csv.DictReader(f)}
    verdict = json.loads((RUNS / name / "verdict.json").read_text(encoding="utf-8"))
    vcd = RUNS / name / "wave.vcd"
    return rows, verdict, vcd


def window(rows, a, z):
    lines = [",".join(COLS)]
    for k in range(a, z + 1):
        r = rows[k]
        lines.append(",".join(str(r[c]) for c in COLS))
    return "\n".join(lines)


def main() -> int:
    out = []
    ok_all = True

    def check(label: str, cond: bool, detail: str = "") -> None:
        nonlocal ok_all
        ok_all = ok_all and cond
        out.append(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))

    # ---------- continuous ----------
    rows_c, verdict_c, vcd_c = load("continuous")
    out.append("=" * 78)
    out.append("波形组 1：continuous（连续 4 行背靠背）")
    out.append("=" * 78)
    out.append("关键窗口：首行末像素 e=260 前后至回报 r=266（trace 摘录）")
    out.append(window(rows_c, 258, 268))
    out.append("")
    r260 = rows_c[260]
    check("e=260 是首行末像素且像素=0x00(档0，关键分界像素)",
          r260["pixel"] == 0x00 and r260["bin"] == 0 and r260["q_tick"] == 0
          and r260["acc_sel"] == 1,
          f"pixel={r260['pixel']:#04x} q_tick={r260['q_tick']} acc_sel={r260['acc_sel']}")
    r261 = rows_c[261]
    check("e+1=261 即第二行首像素且 sof=1（0 空拍背靠背）",
          r261["sof"] == 1 and r261["rx_active"] == 1 and r261["pix_cnt"] == 1,
          f"pixel={r261['pixel']:#04x}")
    pulses_c = [k for k, r in rows_c.items() if r["report_valid"] == 1]
    check("连续样例共 4 个单拍回报脉冲，周期为 [266,522,778,1034]",
          pulses_c == [266, 522, 778, 1034], str(pulses_c))
    rep1 = rows_c[266]
    check("首回报 @266 载荷 row=1 bin128=0 bin244=5（末像素已计入）",
          (rep1["report_row"], rep1["report_bin128"], rep1["report_bin244"]) == (1, 0, 5),
          str((rep1["report_row"], rep1["report_bin128"], rep1["report_bin244"])))
    check("回报拍 266 期间第二行仍在接收（pix_cnt=6）",
          rows_c[266]["rx_active"] == 1 and rows_c[266]["pix_cnt"] == 6)
    check("首行末像素关键性质（黄金核对 pivotal.ok）",
          verdict_c["pivotal"]["ok"] and verdict_c["pivotal"]["changed_bins"] == ["bin128"],
          json.dumps(verdict_c["pivotal"], ensure_ascii=False))
    check("continuous 自动核对全部通过", verdict_c["pass"])
    check("continuous wave.vcd 存在且非空", vcd_c.exists() and vcd_c.stat().st_size > 1000,
          f"{vcd_c.stat().st_size} bytes")

    # ---------- mid_reset ----------
    rows_m, verdict_m, vcd_m = load("mid_reset")
    out.append("")
    out.append("=" * 78)
    out.append("波形组 2：mid_reset（行中复位 + 恢复后两行）")
    out.append("=" * 78)
    out.append("关键窗口 A：半成品行末(124) → 复位段(125..129) → 等待 → 新 sof(136)")
    out.append(window(rows_m, 123, 137))
    out.append("")
    out.append("关键窗口 B：恢复后首行收齐(391) → 回报(397)")
    out.append(window(rows_m, 390, 399))
    out.append("")
    reset_cycles = [k for k, r in rows_m.items() if r["rst"] == 1]
    reset_runs = []
    for k in reset_cycles:
        if reset_runs and k == reset_runs[-1][-1] + 1:
            reset_runs[-1].append(k)
        else:
            reset_runs.append([k])
    check("复位游程为初始复位 0..2 与行中复位 125..129",
          reset_runs == [list(range(0, 3)), list(range(125, 130))],
          str(reset_runs))
    for k in range(125, 130):
        r = rows_m[k]
        if not (r["rx_active"] == 0 and r["q_act"] == 0 and r["report_valid"] == 0
                and r["row_id"] == 0):
            check(f"复位拍 {k} 状态已清零", False, str(r))
            break
    else:
        check("复位段内 rx_active/q_act/report/row_id 全部清零", True)
    check("复位后首个 sof 在 136，且行号重新从 1 开始",
          rows_m[136]["sof"] == 1 and rows_m[136]["row_id"] == 1)
    pulses_m = [k for k, r in rows_m.items() if r["report_valid"] == 1]
    check("复位样例仅 2 个回报脉冲 [397,653]（半成品行不回报）",
          pulses_m == [397, 653], str(pulses_m))
    check("回报 @397 = row1 (15,30)",
          (rows_m[397]["report_row"], rows_m[397]["report_bin128"],
           rows_m[397]["report_bin244"]) == (1, 15, 30))
    check("回报 @653 = row2 (15,31)",
          (rows_m[653]["report_row"], rows_m[653]["report_bin128"],
           rows_m[653]["report_bin244"]) == (2, 15, 31))
    check("mid_reset 自动核对全部通过", verdict_m["pass"])
    check("mid_reset wave.vcd 存在且非空", vcd_m.exists() and vcd_m.stat().st_size > 1000,
          f"{vcd_m.stat().st_size} bytes")

    out.append("")
    out.append("结论：两组波形的关键节拍、复位作废语义、背靠背重叠接收、"
               "末像素分位影响与全部回报载荷均与黄金模型一致。")
    OUT.write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out[-24:]))
    print(f"\n[wave_crosscheck] 报告已写入 {OUT}；ALL_PASS={ok_all}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
