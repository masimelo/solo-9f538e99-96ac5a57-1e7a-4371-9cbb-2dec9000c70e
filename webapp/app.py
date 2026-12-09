#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
webapp/app.py — 测光模块 Flask 网页后端。

路由：
  GET  /                  逐拍查看页面
  GET  /api/health        工具链与综合产物状态
  GET  /api/samples       两组网页样例的元数据与黄金期望
  POST /api/simulate/<n>  网页触发：生成向量 -> 调用 Icarus Verilog 编译仿真
                          -> 解析 trace.csv -> Python 黄金模型核对 -> 返回逐拍数据
  GET  /api/vcd/<rid>     下载某次网页仿真的 wave.vcd
  GET  /api/synth         读取 Yosys LUT4 综合核对结果
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sim.run_sim import run_sample, VCD_REGISTRY  # noqa: E402
from sim.vectors import WEB_SAMPLES, sample_meta  # noqa: E402
from sim.run_pair_sim import (  # noqa: E402
    run_pair_sample, PAIR_VCD_REGISTRY, pair_web_samples_meta,
)
from sim.pair_vectors import WEB_PAIR_SAMPLES  # noqa: E402

WEBAPP_DIR = Path(__file__).resolve().parent
app = Flask(
    __name__,
    template_folder=str(WEBAPP_DIR / "templates"),
    static_folder=str(WEBAPP_DIR / "static"),
)
app.config["JSON_AS_ASCII"] = False


def _tool_version(exe: str, args: list[str]) -> str:
    path = shutil.which(exe)
    if not path:
        return ""
    try:
        cp = subprocess.run([path] + args, capture_output=True, text=True, timeout=20)
        out = (cp.stdout + cp.stderr).strip().splitlines()
        return out[0] if out else ""
    except Exception:
        return ""


@app.route("/")
def index():
    return render_template("index.html", samples=WEB_SAMPLES)


@app.route("/pair")
def pair_index():
    return render_template("pair.html", samples=WEB_PAIR_SAMPLES)


@app.route("/api/health")
def api_health():
    return jsonify({
        "iverilog": _tool_version("iverilog", ["-V"]),
        "vvp": bool(shutil.which("vvp")),
        "yosys": _tool_version("yosys", ["-V"]),
        "web_samples": WEB_SAMPLES,
        "pair_web_samples": WEB_PAIR_SAMPLES,
    })


@app.route("/api/samples")
def api_samples():
    return jsonify({"samples": sample_meta()})


@app.route("/api/simulate/<name>", methods=["POST"])
def api_simulate(name: str):
    if name not in WEB_SAMPLES:
        return jsonify({"error": f"未知样例 {name!r}，网页仅提供 {WEB_SAMPLES}"}), 404
    try:
        result = run_sample(name)
    except Exception as exc:  # noqa: BLE001
        app.logger.exception("simulation failed")
        return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500
    # trace 体积较大但单次约 1000 行，直接返回；run_dir 是服务器临时目录不下发
    result.pop("run_dir", None)
    return jsonify(result)


@app.route("/api/vcd/<run_id>")
def api_vcd(run_id: str):
    path = VCD_REGISTRY.get(run_id)
    if not path or not Path(path).exists():
        return jsonify({"error": "VCD 不存在或已过期，请重新仿真"}), 404
    return send_file(path, as_attachment=True, download_name=f"metering_{run_id}.vcd")


@app.route("/api/synth")
def api_synth():
    depth_path = ROOT / "artifacts" / "synth_depth.json"
    report_path = ROOT / "artifacts" / "synth_report.txt"
    data = {}
    if depth_path.exists():
        data["depth"] = json.loads(depth_path.read_text(encoding="utf-8"))
    if report_path.exists():
        data["report_text"] = report_path.read_text(encoding="utf-8")
    data["available"] = bool(data)
    return jsonify(data)


#------------------------------------------------------------------------------
# 双波段配对模块 row_pair.v 的网页接口
#------------------------------------------------------------------------------
@app.route("/api/pair/samples")
def api_pair_samples():
    return jsonify({"samples": pair_web_samples_meta()})


@app.route("/api/pair/simulate/<name>", methods=["POST"])
def api_pair_simulate(name: str):
    if name not in WEB_PAIR_SAMPLES:
        return jsonify({"error": f"未知配对样例 {name!r}，"
                                 f"网页仅提供 {WEB_PAIR_SAMPLES}"}), 404
    try:
        result = run_pair_sample(name)
    except Exception as exc:  # noqa: BLE001
        app.logger.exception("pair simulation failed")
        return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500
    result.pop("run_dir", None)
    # 黄金参考逐拍表仅用于后端核对，不下发（trace 已含全部实际列）
    if isinstance(result.get("check"), dict):
        result["check"].pop("reference_rows", None)
    return jsonify(result)


@app.route("/api/pair/vcd/<run_id>")
def api_pair_vcd(run_id: str):
    path = PAIR_VCD_REGISTRY.get(run_id)
    if not path or not Path(path).exists():
        return jsonify({"error": "VCD 不存在或已过期，请重新仿真"}), 404
    return send_file(path, as_attachment=True,
                     download_name=f"row_pair_{run_id}.vcd")


@app.route("/api/pair/synth")
def api_pair_synth():
    depth_path = ROOT / "artifacts" / "pair_synth_depth.json"
    report_path = ROOT / "artifacts" / "pair_synth_report.txt"
    data = {}
    if depth_path.exists():
        data["depth"] = json.loads(depth_path.read_text(encoding="utf-8"))
    if report_path.exists():
        data["report_text"] = report_path.read_text(encoding="utf-8")
    data["available"] = bool(data)
    return jsonify(data)


if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("PORT", "8000")),
            debug=False)
