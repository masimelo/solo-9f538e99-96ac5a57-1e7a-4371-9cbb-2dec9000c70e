#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pair_fuzz.py — row_pair.v 随机合法时间线差分测试。

固定随机种子生成 40 条满足协议界的随机扫描（行数、双/单通道、错位 0..8、
早到角色、行间间隙、随机中途复位），每条都走真实 Icarus 仿真并用
run_pair_sim.check_pair_trace 与 PairReference 逐拍核对。
编译只做一次，40 个用例各自独立运行目录。退出码 0 = 全部通过。

用法：python3 sim/pair_fuzz.py [用例数]
"""
from __future__ import annotations

import random
import subprocess
import sys
import tempfile
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SIM_DIR))

from pair_vectors import (  # noqa: E402
    PairScenario, plan_placements, render_timeline, ChanSegment, lcg_bytes,
)
from run_pair_sim import _parse_trace, check_pair_trace, _tool, RTL, TB  # noqa: E402


def main() -> int:
    n_cases = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    build = Path(tempfile.mkdtemp(prefix="pair_fuzz_build_"))
    iverilog = _tool("iverilog")
    vvp = _tool("vvp")
    cp = subprocess.run(
        [iverilog, "-g2001", "-Wall", "-o", str(build / "sim.vvp"),
         str(RTL), str(TB)],
        capture_output=True, text=True, timeout=120)
    if cp.returncode != 0:
        print("FUZZ 编译失败:\n" + (cp.stdout + cp.stderr))
        return 2
    print(f"[pair_fuzz] 编译完成，开始 {n_cases} 条随机时间线差分测试")

    fails = 0
    for seed in range(n_cases):
        r = random.Random(1000 + seed)
        rst_len = r.randint(2, 4)
        resets = [(0, rst_len - 1)]
        t0 = rst_len + r.randint(1, 4)   # 首行必须在初始复位释放之后
        nrows = r.randint(5, 12)
        specs = []
        for i in range(nrows):
            roll = r.random()
            if roll < 0.62:
                specs.append({
                    "row_id": i + 1, "kind": "both",
                    "skew": r.randint(0, 8), "early": r.choice(["A", "B"]),
                    "gap": r.choice([0, 0, 2, 5, 9]),
                    "a_pix": lcg_bytes(256, r.randint(1, 1 << 30)),
                    "b_pix": lcg_bytes(256, r.randint(1, 1 << 30))})
            elif roll < 0.81:
                specs.append({"row_id": i + 1, "kind": "A",
                              "gap": r.choice([0, 3, 6]),
                              "a_pix": lcg_bytes(256, r.randint(1, 1 << 30))})
            else:
                specs.append({"row_id": i + 1, "kind": "B",
                              "gap": r.choice([0, 3, 6]),
                              "b_pix": lcg_bytes(256, r.randint(1, 1 << 30))})

        placements = plan_placements(specs, t0=t0)
        segs = []
        for p in placements:
            if p.a_start is not None:
                segs.append(ChanSegment("A", p.a_start, p.row_id, p.a_pix))
            if p.b_start is not None:
                segs.append(ChanSegment("B", p.b_start, p.row_id, p.b_pix))
        if seed % 2 == 0:
            h_guess = max(s.start + len(s.pixels) for s in segs)
            a = r.randint(t0 + 20, max(t0 + 21, h_guess - 20))
            resets.append((a, a + r.randint(0, 5)))
        words, rr = render_timeline(segs, resets, horizon_tail=20)
        sc = PairScenario(name=f"fuzz{seed}", title="fuzz", description="",
                          words=words, placements=placements, reset_segments=rr)

        case_dir = Path(tempfile.mkdtemp(prefix=f"pair_fuzz_{seed}_"))
        (case_dir / "pair_inputs.hex").write_text(
            "".join("%013X\n" % (w & ((1 << 51) - 1)) for w in words),
            encoding="ascii")
        (case_dir / "pair_cycles.txt").write_text(f"{len(words)}\n",
                                                  encoding="ascii")
        sp = subprocess.run([vvp, str(build / "sim.vvp")], cwd=str(case_dir),
                            capture_output=True, text=True, timeout=120)
        log = sp.stdout + sp.stderr
        if "TB_PAIR_DONE" not in log:
            print(f"seed{seed}: SIM 失败\n{log[-800:]}")
            fails += 1
            continue
        rows = _parse_trace(case_dir)
        verdict = check_pair_trace(sc, rows)
        if not verdict["pass"]:
            fails += 1
            bad = [it for it in verdict["items"] if not it["ok"]]
            print(f"seed{seed}: CHECK FAIL cycles={len(words)} resets={rr}")
            for it in bad[:6]:
                print("   BAD:", it["name"], "::", it["detail"][:300])
        else:
            print(f"seed{seed}: OK cycles={len(words)} "
                  f"groups={len(verdict['observed_groups'])} "
                  f"alarms={len(verdict['observed_alarms'])}")

    print(f"\n[pair_fuzz] DONE fails={fails}/{n_cases}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
