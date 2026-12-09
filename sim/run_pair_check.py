#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_pair_check.py — 双波段配对模块命令行全量自检：
对 sim/pair_vectors.py 的全部场景跑 Icarus 仿真 + 逐拍黄金核对，
产物落到 artifacts/runs/pair_<name>/（pair_trace.csv、wave.vcd、verdict.json），
并写 artifacts/pair_verification_summary.json。

用法：
  python3 sim/run_pair_check.py              # 跑全部配对场景
  python3 sim/run_pair_check.py pair_scan    # 只跑一个
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pair_vectors import PAIR_SCENARIO_BUILDERS, WEB_PAIR_SAMPLES  # noqa: E402
from run_pair_sim import run_pair_scenario, ROOT  # noqa: E402

ART = ROOT / "artifacts"
RUNS = ART / "runs"


def main(argv: list[str]) -> int:
    names = argv[1:] if len(argv) > 1 else list(PAIR_SCENARIO_BUILDERS.keys())
    RUNS.mkdir(parents=True, exist_ok=True)
    summary = {"scenarios": []}
    all_ok = True

    for name in names:
        if name not in PAIR_SCENARIO_BUILDERS:
            print(f"[SKIP] 未知配对场景 {name}")
            continue
        run_dir = RUNS / f"pair_{name}"
        print(f"\n=== 配对仿真场景: {name} ===")
        try:
            res = run_pair_scenario(name, run_dir=run_dir, keep_dir=True)
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            print(f"[FAIL] {name}: 运行异常: {exc}")
            summary["scenarios"].append({"name": name, "pass": False,
                                        "error": str(exc)})
            continue

        verdict = res["check"]
        all_ok = all_ok and verdict["pass"]
        print(f"cycles={res['cycles']} groups={len(verdict['observed_groups'])} "
              f"alarms={len(verdict['observed_alarms'])} "
              f"checks={'PASS' if verdict['pass'] else 'FAIL'}")
        for item in verdict["items"]:
            mark = "OK  " if item["ok"] else "BAD "
            print(f"  [{mark}] {item['name']}" +
                  (f" — {item['detail']}" if (not item["ok"] or "完全一致" in item["name"]) else ""))
        (run_dir / "verdict.json").write_text(
            json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8")
        summary["scenarios"].append({
            "name": name,
            "title": res["title"],
            "pass": verdict["pass"],
            "cycles": res["cycles"],
            "groups": verdict["observed_groups"],
            "alarms": verdict["observed_alarms"],
            "failed_items": [i["name"] for i in verdict["items"] if not i["ok"]],
        })

    summary["all_pass"] = all_ok
    (ART / "pair_verification_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n================ 配对汇总 ================")
    for s in summary["scenarios"]:
        print(f"  {s['name']:28s} {'PASS' if s.get('pass') else 'FAIL'} "
              f"groups={len(s.get('groups', []))} alarms={len(s.get('alarms', []))}")
    print(f"PAIR_ALL_PASS={all_ok}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
