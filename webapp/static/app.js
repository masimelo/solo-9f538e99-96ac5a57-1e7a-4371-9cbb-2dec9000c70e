/* app.js — 测光模块网页前端（原生 JS，无外部依赖） */
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  samples: [],
  selected: "continuous",
  result: null,
  win: { start: 248, end: 278 },
  keyOnly: false,
  selectedCycle: null,
};

const BIN_RANGE = (b) => {
  const lo = (b * 8) & 0xff, hi = Math.min(255, b * 8 + 7);
  return `0x${lo.toString(16).padStart(2, "0")}–0x${hi.toString(16).padStart(2, "0")}`;
};
function binGray(b) {
  const v = Math.round((b / 31) * 255);
  return `rgb(${v},${v},${v})`;
}
function binTextColor(b) {
  return b >= 18 ? "#0b1220" : "#f8fafc";
}

async function fetchJSON(url, opts) {
  const resp = await fetch(url, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
  return data;
}

/* ---------------- 初始化 ---------------- */
async function init() {
  bindControls();
  try {
    const health = await fetchJSON("/api/health");
    const el = $("env-status");
    const parts = [];
    parts.push(health.iverilog ? health.iverilog.split("\n")[0] : "未检测到 iverilog");
    parts.push(health.yosys ? health.yosys : "未检测到 yosys");
    el.textContent = parts.join("\n");
    el.className = "env-status " + (health.iverilog && health.yosys ? "ok" : "bad");
  } catch (e) {
    $("env-status").textContent = "工具链状态获取失败：" + e.message;
    $("env-status").className = "env-status bad";
  }
  try {
    const meta = await fetchJSON("/api/samples");
    state.samples = meta.samples;
    renderSampleCards();
    $("run-btn").disabled = false;
  } catch (e) {
    $("sample-cards").innerHTML = `<div class="loading">样例加载失败：${e.message}</div>`;
  }
  try {
    const synth = await fetchJSON("/api/synth");
    if (synth.available && synth.depth) renderSynth(synth.depth);
  } catch (e) { /* 综合产物可选 */ }
}

function renderSampleCards() {
  const box = $("sample-cards");
  box.innerHTML = "";
  state.samples.forEach((s) => {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "sample-card" + (s.name === state.selected ? " selected" : "");
    card.dataset.name = s.name;
    const pivotal = s.pivotal && s.pivotal.ok
      ? `<span class="pill key">★ 首行末像素改变分位档 ${s.pivotal.changed_bins.join("+")}</span>` : "";
    card.innerHTML = `
      <h3><span class="radio-dot"></span>${s.title}</h3>
      <p>${s.description}</p>
      <div class="sample-meta">
        <span class="pill">${s.cycles} 拍</span>
        <span class="pill">${s.reports} 条回报</span>
        ${pivotal}
      </div>`;
    card.addEventListener("click", () => {
      state.selected = s.name;
      document.querySelectorAll(".sample-card").forEach((c) =>
        c.classList.toggle("selected", c.dataset.name === s.name));
    });
    box.appendChild(card);
  });
}

function renderSynth(d) {
  $("synth-panel").hidden = false;
  const v = d.verdict, c = d.counts, dep = d.depth;
  const badge = $("synth-verdict");
  badge.textContent = v.all_pass ? "✓ 全部约束通过" : "✗ 存在违例";
  badge.className = "badge " + (v.all_pass ? "pass" : "fail");
  const widthDist = Object.entries(c.lut_width_distribution)
    .map(([w, n]) => `${w}输入×${n}`).join("，");
  $("synth-chips").innerHTML = `
    <div class="chip"><span class="k">4 输入 LUT 单元</span><span class="v">${c.lut4_or_smaller_cells}</span></div>
    <div class="chip"><span class="k">LUT 宽度分布</span><span class="v" style="font-size:13px">${widthDist}</span></div>
    <div class="chip"><span class="k">触发器</span><span class="v">${c.ff_cells}</span></div>
    <div class="chip"><span class="k">锁存器</span><span class="v ${c.latch_cells === 0 ? "good" : "warn"}">${c.latch_cells}</span></div>
    <div class="chip"><span class="k">最长组合路径</span><span class="v ${dep.pass ? "good" : "warn"}">${dep.max_comb_lut_levels} / ${dep.limit} 级</span></div>
    <div class="chip"><span class="k">Yosys check</span><span class="v good" style="font-size:15px">${JSON.stringify(c.yosys_check_problems)}</span></div>`;
  if (d.report_text) $("synth-report").textContent = d.report_text;
  else fetch("/api/synth").then((r) => r.json()).then((j) => {
    if (j.report_text) $("synth-report").textContent = j.report_text;
  });
}

/* ---------------- 运行仿真 ---------------- */
function bindControls() {
  $("run-btn").addEventListener("click", runSimulation);
  $("key-only").addEventListener("change", (e) => {
    state.keyOnly = e.target.checked;
    renderCycleTable();
  });
  $("goto-report").addEventListener("change", (e) => {
    const k = parseInt(e.target.value, 10);
    if (!Number.isNaN(k)) focusCycle(k, true);
  });
  $("w-apply").addEventListener("click", () => {
    state.win.start = Math.max(0, parseInt($("w-start").value, 10) || 0);
    state.win.end = Math.min(state.result.cycles - 1, parseInt($("w-end").value, 10) || state.win.start);
    if (state.win.end < state.win.start) state.win.end = state.win.start;
    renderWave();
  });
  document.querySelectorAll("[data-zoom]").forEach((b) => b.addEventListener("click", () => zoomWave(b.dataset.zoom === "in" ? 0.6 : 1.7)));
  document.querySelectorAll("[data-pan]").forEach((b) => b.addEventListener("click", () => panWave(parseInt(b.dataset.pan, 10))));
  $("w-preset").addEventListener("change", (e) => {
    const v = e.target.value;
    if (!v || !state.result) return;
    const [a, z] = v.split("__").map(Number);
    state.win = { start: a, end: z };
    renderWave();
    e.target.value = "";
  });
  $("wave-svg").addEventListener("click", (e) => {
    const hit = e.target.closest("[data-cycle]");
    if (hit) focusCycle(parseInt(hit.dataset.cycle, 10), true);
  });
}

async function runSimulation() {
  const btn = $("run-btn"), status = $("run-status");
  btn.disabled = true;
  status.className = "run-status busy";
  status.textContent = `正在调用 Icarus Verilog 仿真「${state.selected}」…（编译+约千拍仿真+核对）`;
  const t0 = performance.now();
  try {
    const data = await fetchJSON(`/api/simulate/${state.selected}`, { method: "POST" });
    state.result = data;
    const ms = Math.round(performance.now() - t0);
    status.className = "run-status done";
    status.textContent = `完成：${data.cycles} 拍，${data.check.observed_reports.length} 条回报，核对${data.check.pass ? "全部通过" : "存在失败"}（网页耗时 ${ms} ms）`;
    $("vcd-link").href = `/api/vcd/${data.run_id}`;
    $("vcd-link").hidden = false;
    renderVerdict(data);
    renderReports(data);
    renderCycleTable();
    buildWavePresets(data);
    setDefaultWindow(data);
    renderWave();
    $("verdict-panel").hidden = false;
    $("report-panel").hidden = false;
    $("wave-panel").hidden = false;
    $("cycle-panel").hidden = false;
    if (!data.check.pass) {
      $("verdict-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    }
  } catch (e) {
    status.className = "run-status error";
    status.textContent = "仿真失败：" + e.message;
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- 核对结果 ---------------- */
function renderVerdict(data) {
  const v = data.check;
  const banner = $("verdict-banner");
  banner.textContent = v.pass ? "✓ 全部核对项通过" : "✗ 有核对项失败";
  banner.className = "badge " + (v.pass ? "pass" : "fail");
  const ul = $("check-list");
  ul.innerHTML = "";
  v.items.forEach((it) => {
    const li = document.createElement("li");
    li.className = it.ok ? "ok" : "bad";
    const mk = document.createElement("span");
    mk.className = "mk";
    mk.textContent = it.ok ? "✓" : "✗";
    const txt = document.createElement("span");
    txt.textContent = it.name;
    li.appendChild(mk);
    li.appendChild(txt);
    if (!it.ok || it.name.includes("完全一致")) {
      const det = document.createElement("div");
      det.className = "detail";
      det.textContent = it.detail || "";
      li.appendChild(det);
    }
    ul.appendChild(li);
  });
  const pb = $("pivotal-box");
  if (v.pivotal && v.pivotal.ok) {
    const p = v.pivotal;
    pb.hidden = false;
    pb.innerHTML = `★ 连续行样例首行末像素（pixel=0x${p.last_pixel.toString(16).padStart(2, "0")}，档 ${p.last_pixel_bin}）关键核对：
      不计末像素时 bin128=${p.bin128_without_last} / bin244=${p.bin244_without_last}；
      计入末像素后 bin128=<b>${p.bin128_with_last}</b> / bin244=${p.bin244_with_last}；
      改变档位：<b>${p.changed_bins.join("、") || "无"}</b>。`;
  } else {
    pb.hidden = true;
  }
}

/* ---------------- 回报表 ---------------- */
function renderReports(data) {
  const tb = $("report-table").querySelector("tbody");
  tb.innerHTML = "";
  const sel = $("goto-report");
  sel.innerHTML = '<option value="">—</option>';
  data.check.expected_reports.forEach((r) => {
    const rowNo = r.row_id ?? r.row;
    const endC = r.end_cycle ?? (r.cycle - 6);
    const repC = r.report_cycle ?? r.cycle;
    const lat = repC - endC;
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>第 ${rowNo} 行</td>
      <td>${endC}</td>
      <td style="color:#86efac;font-weight:700">${repC}</td>
      <td>${lat} 拍 ${lat <= 8 ? "✓" : "✗"}</td>
      <td><span class="bin-chip" style="background:${binGray(r.bin128)};color:${binTextColor(r.bin128)}">${r.bin128}</span></td>
      <td>${BIN_RANGE(r.bin128)}</td>
      <td><span class="bin-chip" style="background:${binGray(r.bin244)};color:${binTextColor(r.bin244)}">${r.bin244}</span></td>
      <td>${BIN_RANGE(r.bin244)}</td>`;
    tb.appendChild(tr);
    const opt = document.createElement("option");
    opt.value = repC;
    opt.textContent = `第${rowNo}行回报 @拍${repC}`;
    sel.appendChild(opt);
  });
}

/* ---------------- 逐拍表 ---------------- */
function renderCycleTable() {
  if (!state.result) return;
  const rows = state.result.trace;
  const tbody = $("cycle-table").querySelector("tbody");
  const frag = document.createDocumentFragment();
  let shown = 0;
  rows.forEach((r) => {
    const isKey = r.rst === 1 || r.sof === 1 || r.report_valid === 1 || r.q_act === 1 && r.q_tick <= 5;
    if (state.keyOnly && !isKey) return;
    shown++;
    const tr = document.createElement("tr");
    tr.dataset.cycle = r.cycle;
    if (r.report_valid === 1) tr.className = "row-rep";
    else if (r.rst === 1) tr.className = "row-rst";
    else if (r.sof === 1) tr.className = "row-sof";
    if (state.selectedCycle === r.cycle) tr.classList.add("row-selected");
    const px = r.pixel;
    tr.innerHTML = `
      <td class="cycle-idx">${r.cycle}</td>
      <td class="${r.rst ? "cell-1" : ""}">${r.rst}</td>
      <td class="${r.sof ? "cell-hi" : ""}">${r.sof}</td>
      <td>0x${px.toString(16).padStart(2, "0").toUpperCase()}</td>
      <td>${px}</td>
      <td><span class="bin-chip" style="background:${binGray(r.bin)};color:${binTextColor(r.bin)}">${r.bin}</span></td>
      <td>${r.rx_active}</td>
      <td>${r.pix_cnt}</td>
      <td>${r.acc_sel}</td>
      <td>${r.row_id}</td>
      <td>${r.q_tick === 7 ? "—" : r.q_tick}</td>
      <td class="${r.report_valid ? "cell-1" : ""}" style="${r.report_valid ? "color:#86efac" : ""}">${r.report_valid}</td>
      <td>${r.report_row || ""}</td>
      <td>${r.report_bin128 || ""}</td>
      <td>${r.report_bin244 || ""}</td>`;
    tr.addEventListener("click", () => {
      state.selectedCycle = r.cycle;
      document.querySelectorAll("#cycle-table tr.row-selected").forEach((x) => x.classList.remove("row-selected"));
      tr.classList.add("row-selected");
      centerWaveOn(r.cycle);
    });
    frag.appendChild(tr);
  });
  tbody.innerHTML = "";
  tbody.appendChild(frag);
  $("row-count").textContent = `显示 ${shown} / ${rows.length} 拍`;
}

function focusCycle(k, scrollTable) {
  state.selectedCycle = k;
  centerWaveOn(k);
  renderWave();
  const tr = document.querySelector(`#cycle-table tr[data-cycle="${k}"]`);
  if (tr) {
    document.querySelectorAll("#cycle-table tr.row-selected").forEach((x) => x.classList.remove("row-selected"));
    tr.classList.add("row-selected");
    if (scrollTable) tr.scrollIntoView({ block: "center", behavior: "smooth" });
  }
}
function centerWaveOn(k) {
  const span = 30;
  const N = state.result.cycles;
  state.win.start = Math.max(0, k - span);
  state.win.end = Math.min(N - 1, k + span);
  $("w-start").value = state.win.start;
  $("w-end").value = state.win.end;
}

/* ---------------- 波形 SVG ---------------- */
const ML = 104, MR = 14, TOP = 26;
const LANES = [
  { key: "rst", label: "rst(同步复位)", h: 20 },
  { key: "sof", label: "sof(行首)", h: 20 },
  { key: "bin", label: "pixel 亮度档", h: 36 },
  { key: "q", label: "分位流水线 q_tick", h: 22 },
  { key: "rep", label: "report 回报", h: 26 },
];
const GAP = 10;

function setDefaultWindow(data) {
  const reps = data.check.expected_reports;
  if (data.name === "mid_reset") {
    state.win = { start: 118, end: 146 };   // 行中复位 + 复位后等 sof/新行首
  } else if (reps.length) {
    const r = reps[0];
    state.win = { start: r.end_cycle - 12, end: r.report_cycle + 8 }; // 首行末像素→回报
  } else {
    state.win = { start: 0, end: Math.min(80, data.cycles - 1) };
  }
  $("w-start").value = state.win.start;
  $("w-end").value = state.win.end;
}

function buildWavePresets(data) {
  const sel = $("w-preset");
  sel.innerHTML = '<option value="">关键窗口预设…</option>';
  const add = (label, a, z) => {
    const o = document.createElement("option");
    o.value = `${Math.max(0, a)}__${Math.min(data.cycles - 1, z)}`;
    o.textContent = label;
    sel.appendChild(o);
  };
  add("全览（全部拍）", 0, data.cycles - 1);
  // 复位段
  let rs = null;
  data.trace.forEach((r) => {
    if (r.rst === 1 && rs === null) rs = r.cycle;
    if (r.rst === 0 && rs !== null) { add(`复位段 @${rs}..${r.cycle - 1}`, rs - 8, r.cycle + 16); rs = null; }
  });
  if (rs !== null) add(`复位段 @${rs}..`, rs - 8, data.cycles - 1);
  // 每条回报
  data.check.expected_reports.forEach((r) => {
    const rowNo = r.row_id ?? r.row;
    const endC = r.end_cycle ?? (r.cycle - 6);
    const repC = r.report_cycle ?? r.cycle;
    add(`第${rowNo}行 末像素${endC}→回报${repC}`, endC - 14, repC + 8);
  });
}

function zoomWave(factor) {
  const { start, end } = state.win;
  const c = (start + end) / 2;
  let n = Math.round((end - start + 1) * factor);
  n = Math.max(8, Math.min(state.result.cycles, n));
  state.win.start = Math.max(0, Math.round(c - n / 2));
  state.win.end = Math.min(state.result.cycles - 1, state.win.start + n - 1);
  if (state.win.end - state.win.start + 1 < n) state.win.start = Math.max(0, state.win.end - n + 1);
  $("w-start").value = state.win.start; $("w-end").value = state.win.end;
  renderWave();
}
function panWave(delta) {
  const n = state.win.end - state.win.start + 1;
  state.win.start = Math.max(0, Math.min(state.result.cycles - n, state.win.start + delta));
  state.win.end = state.win.start + n - 1;
  $("w-start").value = state.win.start; $("w-end").value = state.win.end;
  renderWave();
}

function renderWave() {
  if (!state.result) return;
  const svg = $("wave-svg");
  const { start: w0, end: w1 } = state.win;
  const rows = state.result.trace;
  const byCycle = new Map(rows.map((r) => [r.cycle, r]));
  const n = w1 - w0 + 1;
  const W = 1120;
  const plotW = W - ML - MR;
  const cw = plotW / n;
  const H = TOP + LANES.reduce((s, l) => s + l.h + GAP, 0) + 18;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("height", H);
  const x = (c) => ML + (c - w0) * cw;
  const rectW = Math.max(cw - 0.6, 0.8);
  let html = "";

  // 周期网格与坐标标签
  const step = Math.max(1, Math.ceil(n / 14));
  for (let c = w0 - (w0 % step); c <= w1; c += step) {
    if (c < w0) continue;
    html += `<line class="wave-grid-line" x1="${x(c)}" y1="${TOP - 6}" x2="${x(c)}" y2="${H - 14}"/>`;
    html += `<text class="wave-grid-label" x="${x(c) + 2}" y="${TOP - 8}">${c}</text>`;
  }

  let y = TOP;
  LANES.forEach((lane) => {
    const ly = y;
    html += `<text class="wave-lane-label" x="8" y="${ly + lane.h / 2 + 4}">${lane.label}</text>`;
    html += `<line class="wave-lane-sep" x1="${ML}" y1="${ly + lane.h + GAP / 2}" x2="${W - MR}" y2="${ly + lane.h + GAP / 2}"/>`;
    for (let c = w0; c <= w1; c++) {
      const r = byCycle.get(c);
      if (!r) continue;
      const cx = x(c);
      const title = `拍 ${c}：rst=${r.rst} sof=${r.sof} pixel=0x${r.pixel.toString(16).padStart(2, "0")} bin=${r.bin} q_tick=${r.q_tick === 7 ? "idle" : r.q_tick} report_valid=${r.report_valid}${r.report_valid ? ` row=${r.report_row} b128=${r.report_bin128} b244=${r.report_bin244}` : ""}`;
      let body = "";
      if (lane.key === "rst" && r.rst === 1) {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 2}" width="${rectW}" height="${lane.h - 4}" fill="#ef4444" opacity="0.85"><title>${title}</title></rect>`;
      } else if (lane.key === "sof" && r.sof === 1) {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 2}" width="${Math.max(rectW, 3)}" height="${lane.h - 4}" fill="#3b82f6"><title>${title}</title></rect>`;
      } else if (lane.key === "bin") {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 2}" width="${rectW}" height="${lane.h - 4}" fill="${binGray(r.bin)}" stroke="#0b101c" stroke-width="0.3"><title>${title}</title></rect>`;
        if (cw >= 15) body += `<text x="${cx + cw / 2}" y="${ly + lane.h / 2 + 4}" text-anchor="middle" font-size="10" font-family="var(--mono)" fill="${binTextColor(r.bin)}" pointer-events="none">${r.bin}</text>`;
      } else if (lane.key === "q") {
        if (r.q_act === 1 && r.q_tick <= 5) {
          const shade = ["#c4b5fd", "#a78bfa", "#8b5cf6", "#7c3aed", "#6d28d9", "#5b21b6"][r.q_tick] || "#8b5cf6";
          body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 3}" width="${rectW}" height="${lane.h - 6}" fill="${shade}"><title>${title}</title></rect>`;
          if (cw >= 12) body += `<text x="${cx + cw / 2}" y="${ly + lane.h / 2 + 4}" text-anchor="middle" font-size="10" fill="#fff" pointer-events="none">${r.q_tick}</text>`;
        }
      } else if (lane.key === "rep" && r.report_valid === 1) {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx - 1}" y="${ly}" width="${Math.max(cw + 2, 6)}" height="${lane.h}" rx="3" fill="#22c55e"><title>${title}</title></rect>`;
        if (cw >= 10) {
          body += `<text x="${cx + cw / 2}" y="${ly - 2}" text-anchor="middle" font-size="10" font-family="var(--mono)" fill="#86efac" pointer-events="none">R${r.report_row}:${r.report_bin128}/${r.report_bin244}</text>`;
        }
      }
      html += body;
      // 透明命中列，保证任意周期可点
      if (!body) {
        html += `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly}" width="${rectW}" height="${lane.h}" fill="transparent"><title>${title}</title></rect>`;
      }
    }
    y += lane.h + GAP;
  });

  // 选中周期竖线
  if (state.selectedCycle !== null && state.selectedCycle >= w0 && state.selectedCycle <= w1) {
    const sx = x(state.selectedCycle);
    html += `<line x1="${sx}" y1="${TOP - 6}" x2="${sx}" y2="${H - 14}" stroke="#fbbf24" stroke-width="1.4" stroke-dasharray="4 3" pointer-events="none"/>`;
  }
  svg.innerHTML = html;
}

document.addEventListener("DOMContentLoaded", init);
