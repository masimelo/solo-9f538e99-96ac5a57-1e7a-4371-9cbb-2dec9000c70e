#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_check.py — 命令行全量自检：对所有样例跑 Icarus 仿真 + 黄金核对，
产物落到 artifacts/runs/<name>/（trace.csv、wave.vcd、sim 日志），
并写 artifacts/verification_summary.json。

用法：
  python3 sim/run_check.py              # 跑全部场景
  python3 sim/run_check.py continuous   # 只跑一个
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from vectors import SCENARIO_BUILDERS, WEB_SAMPLES  # noqa: E402
from run_sim import run_scenario, ROOT  # noqa: E402

ART = ROOT / "artifacts"
RUNS = ART / "runs"


def main(argv: list[str]) -> int:
    names = argv[1:] if len(argv) > 1 else list(SCENARIO_BUILDERS.keys())
    RUNS.mkdir(parents=True, exist_ok=True)
    summary = {"scenarios": []}
    all_ok = True

    for name in names:
        if name not in SCENARIO_BUILDERS:
            print(f"[SKIP] 未知场景 {name}")
            continue
        run_dir = RUNS / name
        print(f"\n=== 仿真场景: {name} ===")
        try:
            res = run_scenario(name, run_dir=run_dir, keep_dir=True)
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            print(f"[FAIL] {name}: 运行异常: {exc}")
            summary["scenarios"].append({"name": name, "pass": False,
                                         "error": str(exc)})
            continue

        verdict = res["check"]
        all_ok = all_ok and verdict["pass"]
        print(f"cycles={res['cycles']} reports={len(verdict['observed_reports'])} "
              f"checks={'PASS' if verdict['pass'] else 'FAIL'}")
        for item in verdict["items"]:
            mark = "OK  " if item["ok"] else "BAD "
            print(f"  [{mark}] {item['name']}" +
                  (f" — {item['detail']}" if (not item['ok'] or item['name'].startswith('回报周期')) else ""))
        (run_dir / "verdict.json").write_text(
            json.dumps(verdict, ensure_ascii=False, indent=2), encoding="utf-8")
        summary["scenarios"].append({
            "name": name,
            "title": res["title"],
            "pass": verdict["pass"],
            "cycles": res["cycles"],
            "reports": verdict["observed_reports"],
            "pivotal": verdict.get("pivotal"),
            "failed_items": [i["name"] for i in verdict["items"] if not i["ok"]],
        })

    summary["all_pass"] = all_ok
    (ART / "verification_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n================ 汇总 ================")
    for s in summary["scenarios"]:
        print(f"  {s['name']:28s} {'PASS' if s.get('pass') else 'FAIL'} "
              f"reports={len(s.get('reports', []))}")
    print(f"ALL_PASS={all_ok}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
