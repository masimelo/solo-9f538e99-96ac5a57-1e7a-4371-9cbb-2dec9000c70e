/* pair.js — 双波段配对模块网页前端（原生 JS，无外部依赖） */
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  samples: [],
  selected: "pair_scan",
  result: null,
  win: { start: 0, end: 42 },
  keyOnly: false,
  selectedCycle: null,
};

function gray(v) {
  return `rgb(${v},${v},${v})`;
}
function textOnGray(v) {
  return v >= 150 ? "#0b1220" : "#f8fafc";
}
function missText(m) {
  if (m === 1) return "A 缺（仅 B 到）";
  if (m === 2) return "B 缺（仅 A 到）";
  return `编码${m}`;
}
function hex2(v) {
  return "0x" + (v & 0xff).toString(16).padStart(2, "0").toUpperCase();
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
    const meta = await fetchJSON("/api/pair/samples");
    state.samples = meta.samples;
    renderSampleCards();
    $("pair-run-btn").disabled = false;
  } catch (e) {
    $("pair-sample-cards").innerHTML =
      `<div class="loading">样例加载失败：${e.message}</div>`;
  }
  try {
    const synth = await fetchJSON("/api/pair/synth");
    if (synth.available && synth.depth) renderSynth(synth.depth);
  } catch (e) { /* 综合产物可选 */ }
}

function renderSampleCards() {
  const box = $("pair-sample-cards");
  box.innerHTML = "";
  state.samples.forEach((s) => {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "sample-card" + (s.name === state.selected ? " selected" : "");
    card.dataset.name = s.name;
    const feat = (s.features || []).map((f) =>
      `<span class="pill key">${f}</span>`).join("");
    card.innerHTML = `
      <h3><span class="radio-dot"></span>${s.title}</h3>
      <p>${s.description}</p>
      <div class="sample-meta">
        <span class="pill">${s.cycles} 拍</span>
        <span class="pill">${s.pair_groups} 个配对行 / ${s.pair_beats} 对</span>
        <span class="pill">${s.alarms} 条缺行告警</span>
        ${feat}
      </div>`;
    card.addEventListener("click", () => {
      state.selected = s.name;
      document.querySelectorAll("#pair-sample-cards .sample-card").forEach((c) =>
        c.classList.toggle("selected", c.dataset.name === s.name));
    });
    box.appendChild(card);
  });
}

function renderSynth(d) {
  $("pair-synth-panel").hidden = false;
  const v = d.verdict, c = d.counts, dep = d.depth, st = d.storage;
  const badge = $("pair-synth-verdict");
  badge.textContent = v.all_pass ? "✓ 全部约束通过" : "✗ 存在违例";
  badge.className = "badge " + (v.all_pass ? "pass" : "fail");
  const widthDist = Object.entries(c.lut_width_distribution)
    .map(([w, n]) => `${w}输入×${n}`).join("，");
  const arrTxt = st.arrays.map((a) => `${a.name} ${a.depth}B`).join(" + ");
  $("pair-synth-chips").innerHTML = `
    <div class="chip"><span class="k">像素暂存合计（${arrTxt}）</span><span class="v ${st.pass ? "good" : "warn"}">${st.total_pixel_bytes} / ${st.limit_bytes} 字节</span></div>
    <div class="chip"><span class="k">4 输入 LUT 单元</span><span class="v">${c.lut4_or_smaller_cells}</span></div>
    <div class="chip"><span class="k">LUT 宽度分布</span><span class="v" style="font-size:13px">${widthDist}</span></div>
    <div class="chip"><span class="k">触发器</span><span class="v">${c.ff_cells}</span></div>
    <div class="chip"><span class="k">锁存器</span><span class="v ${c.latch_cells === 0 ? "good" : "warn"}">${c.latch_cells}</span></div>
    <div class="chip"><span class="k">最长组合路径</span><span class="v ${dep.pass ? "good" : "warn"}">${dep.max_comb_lut_levels} / ${dep.limit} 级</span></div>
    <div class="chip"><span class="k">Yosys check</span><span class="v good" style="font-size:15px">${JSON.stringify(c.yosys_check_problems)}</span></div>`;
  if (d.report_text) $("pair-synth-report").textContent = d.report_text;
  else fetch("/api/pair/synth").then((r) => r.json()).then((j) => {
    if (j.report_text) $("pair-synth-report").textContent = j.report_text;
  });
}

/* ---------------- 控件绑定 ---------------- */
function bindControls() {
  $("pair-run-btn").addEventListener("click", runSimulation);
  $("p-key-only").addEventListener("change", (e) => {
    state.keyOnly = e.target.checked;
    renderCycleTable();
  });
  $("p-goto-event").addEventListener("change", (e) => {
    const k = parseInt(e.target.value, 10);
    if (!Number.isNaN(k)) focusCycle(k, true);
  });
  $("p-w-apply").addEventListener("click", () => {
    state.win.start = Math.max(0, parseInt($("p-w-start").value, 10) || 0);
    state.win.end = Math.min(state.result.cycles - 1,
      parseInt($("p-w-end").value, 10) || state.win.start);
    if (state.win.end < state.win.start) state.win.end = state.win.start;
    renderWave();
  });
  document.querySelectorAll("[data-pzoom]").forEach((b) =>
    b.addEventListener("click", () => zoomWave(b.dataset.pzoom === "in" ? 0.6 : 1.7)));
  document.querySelectorAll("[data-ppan]").forEach((b) =>
    b.addEventListener("click", () => panWave(parseInt(b.dataset.ppan, 10))));
  $("p-w-preset").addEventListener("change", (e) => {
    const v = e.target.value;
    if (!v || !state.result) return;
    const [a, z] = v.split("__").map(Number);
    state.win = { start: a, end: z };
    renderWave();
    e.target.value = "";
  });
  $("pair-wave-svg").addEventListener("click", (e) => {
    const hit = e.target.closest("[data-cycle]");
    if (hit) focusCycle(parseInt(hit.dataset.cycle, 10), true);
  });
}

async function runSimulation() {
  const btn = $("pair-run-btn"), status = $("pair-run-status");
  btn.disabled = true;
  status.className = "run-status busy";
  status.textContent = `正在调用 Icarus 仿真「${state.selected}」…（编译+逐拍仿真+黄金核对）`;
  const t0 = performance.now();
  try {
    const data = await fetchJSON(`/api/pair/simulate/${state.selected}`, { method: "POST" });
    state.result = data;
    const ms = Math.round(performance.now() - t0);
    const ck = data.check;
    status.className = "run-status done";
    status.textContent = `完成：${data.cycles} 拍，${ck.observed_groups.length} 个配对行、` +
      `${ck.observed_alarms.length} 条告警，核对${ck.pass ? "全部通过" : "存在失败"}（网页耗时 ${ms} ms）`;
    $("pair-vcd-link").href = `/api/pair/vcd/${data.run_id}`;
    $("pair-vcd-link").hidden = false;
    renderVerdict(data);
    renderEvents(data);
    renderCycleTable();
    buildWavePresets(data);
    setDefaultWindow(data);
    renderWave();
    ["pair-verdict-panel", "pair-events-panel", "pair-wave-panel", "pair-cycle-panel"]
      .forEach((id) => { $(id).hidden = false; });
    if (!data.check.pass) $("pair-verdict-panel").scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    status.className = "run-status error";
    status.textContent = "仿真失败：" + e.message;
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- 核对清单 ---------------- */
function renderVerdict(data) {
  const v = data.check;
  const banner = $("pair-verdict-banner");
  banner.textContent = v.pass ? "✓ 全部核对项通过（含 33 列逐拍黄金比对）" : "✗ 有核对项失败";
  banner.className = "badge " + (v.pass ? "pass" : "fail");
  const ul = $("pair-check-list");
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
}

/* ---------------- 事件表 ---------------- */
function renderEvents(data) {
  const gtb = $("pair-group-table").querySelector("tbody");
  gtb.innerHTML = "";
  data.check.observed_groups.forEach((g) => {
    const tr = document.createElement("tr");
    const truncated = g.count < 256;
    tr.innerHTML = `
      <td>第 ${g.row} 行${truncated ? ' <span class="pill key">复位截断</span>' : ""}</td>
      <td style="color:#86efac;font-weight:700">${g.start_cycle}</td>
      <td>${g.end_cycle}</td>
      <td>${g.count}${g.count === 256 ? " ✓" : ""}</td>
      <td>${g.cols_ok === false ? "✗" : "0..255 ✓"}</td>
      <td><span class="bin-chip" style="background:${gray(g.first_a)};color:${textOnGray(g.first_a)}">${hex2(g.first_a)}</span>
          <span class="bin-chip" style="background:${gray(g.first_b)};color:${textOnGray(g.first_b)}">${hex2(g.first_b)}</span></td>`;
    gtb.appendChild(tr);
  });
  const atb = $("alarm-table").querySelector("tbody");
  atb.innerHTML = "";
  const sel = $("p-goto-event");
  sel.innerHTML = '<option value="">—</option>';
  data.check.observed_alarms.forEach((a) => {
    const tr = document.createElement("tr");
    tr.className = "row-alarm";
    tr.innerHTML = `
      <td style="color:#fdba74;font-weight:700">${a.cycle}</td>
      <td>第 ${a.row} 行</td>
      <td style="color:#fca5a5;font-weight:700">${missText(a.miss)}</td>
      <td>${a.miss}</td>`;
    atb.appendChild(tr);
    const opt = document.createElement("option");
    opt.value = a.cycle;
    opt.textContent = `缺行告警 行${a.row} @拍${a.cycle}（${missText(a.miss)}）`;
    sel.appendChild(opt);
  });
  data.check.observed_groups.forEach((g) => {
    const opt = document.createElement("option");
    opt.value = g.start_cycle;
    opt.textContent = `第${g.row}行像素对开始 @拍${g.start_cycle}`;
    sel.appendChild(opt);
  });
}

/* ---------------- 逐拍表 ---------------- */
function renderCycleTable() {
  if (!state.result) return;
  const rows = state.result.trace;
  const tbody = $("pair-cycle-table").querySelector("tbody");
  const frag = document.createDocumentFragment();
  let shown = 0;
  rows.forEach((r) => {
    // 关键拍：复位、任一路行首、缺行告警，以及每个配对行的首/末对（列 0/255）
    const isKey = r.rst === 1 || r.a_sof === 1 || r.b_sof === 1 ||
      r.alarm_valid === 1 ||
      (r.pair_valid === 1 && (r.pair_col === 0 || r.pair_col === 255));
    if (state.keyOnly && !isKey) return;
    shown++;
    const tr = document.createElement("tr");
    tr.dataset.cycle = r.cycle;
    if (r.alarm_valid === 1) tr.className = "row-alarm";
    else if (r.rst === 1) tr.className = "row-rst";
    else if (r.pair_valid === 1) tr.className = "row-pair";
    else if (r.a_sof === 1) tr.className = "row-sof-a";
    else if (r.b_sof === 1) tr.className = "row-sof-b";
    if (state.selectedCycle === r.cycle) tr.classList.add("row-selected");
    tr.innerHTML = `
      <td class="cycle-idx">${r.cycle}</td>
      <td class="${r.rst ? "cell-1" : ""}">${r.rst}</td>
      <td class="${r.a_sof ? "cell-a" : ""}">${r.a_sof}</td>
      <td>${r.a_sof ? r.a_row : ""}</td>
      <td><span class="bin-chip" style="background:${gray(r.a_pix)};color:${textOnGray(r.a_pix)}">${hex2(r.a_pix)}</span></td>
      <td class="${r.b_sof ? "cell-b" : ""}">${r.b_sof}</td>
      <td>${r.b_sof ? r.b_row : ""}</td>
      <td><span class="bin-chip" style="background:${gray(r.b_pix)};color:${textOnGray(r.b_pix)}">${hex2(r.b_pix)}</span></td>
      <td class="${r.pair_valid ? "cell-ok" : ""}">${r.pair_valid}</td>
      <td>${r.pair_valid ? r.pair_row : ""}</td>
      <td>${r.pair_valid ? r.pair_col : ""}</td>
      <td>${r.pair_valid ? `<span class="bin-chip" style="background:${gray(r.pair_a)};color:${textOnGray(r.pair_a)}">${hex2(r.pair_a)}</span>` : ""}</td>
      <td>${r.pair_valid ? `<span class="bin-chip" style="background:${gray(r.pair_b)};color:${textOnGray(r.pair_b)}">${hex2(r.pair_b)}</span>` : ""}</td>
      <td class="${r.alarm_valid ? "cell-alarm" : ""}">${r.alarm_valid}</td>
      <td>${r.alarm_valid ? r.alarm_row : ""}</td>
      <td>${r.alarm_valid ? r.alarm_miss : ""}</td>
      <td>${r.pend_v ? r.pend_age : "—"}</td>
      <td>${r.rx_a ? r.cnt_a : ""}</td>
      <td>${r.rx_b ? r.cnt_b : ""}</td>`;
    tr.addEventListener("click", () => {
      state.selectedCycle = r.cycle;
      document.querySelectorAll("#pair-cycle-table tr.row-selected").forEach((x) =>
        x.classList.remove("row-selected"));
      tr.classList.add("row-selected");
      centerWaveOn(r.cycle);
    });
    frag.appendChild(tr);
  });
  tbody.innerHTML = "";
  tbody.appendChild(frag);
  $("p-row-count").textContent = `显示 ${shown} / ${rows.length} 拍`;
}

function focusCycle(k, scrollTable) {
  state.selectedCycle = k;
  centerWaveOn(k);
  renderWave();
  const tr = document.querySelector(`#pair-cycle-table tr[data-cycle="${k}"]`);
  if (tr) {
    document.querySelectorAll("#pair-cycle-table tr.row-selected").forEach((x) =>
      x.classList.remove("row-selected"));
    tr.classList.add("row-selected");
    if (scrollTable) tr.scrollIntoView({ block: "center", behavior: "smooth" });
  }
}
function centerWaveOn(k) {
  const span = 26;
  const N = state.result.cycles;
  state.win.start = Math.max(0, k - span);
  state.win.end = Math.min(N - 1, k + span);
  $("p-w-start").value = state.win.start;
  $("p-w-end").value = state.win.end;
}

/* ---------------- 波形 SVG ---------------- */
const ML = 118, MR = 14, TOP = 26;
const LANES = [
  { key: "rst", label: "rst 复位", h: 18 },
  { key: "asof", label: "A 行首(蓝)", h: 22 },
  { key: "apx", label: "A 像素灰度", h: 34 },
  { key: "bsof", label: "B 行首(紫)", h: 22 },
  { key: "bpx", label: "B 像素灰度", h: 34 },
  { key: "pair", label: "像素对 pair", h: 30 },
  { key: "alarm", label: "缺行告警", h: 24 },
];
const GAP = 10;

function setDefaultWindow(data) {
  if (data.name === "pair_mid_reset") {
    state.win = { start: 80, end: 112 };   // 错位配对 -> 90..94 复位 -> 新行首@101
  } else if (data.name === "pair_scan") {
    state.win = { start: 0, end: 42 };     // 初始复位 + 行1 A@6/B@14 + 首对@16
  } else {
    const a = data.check.observed_alarms[0];
    const g = data.check.observed_groups[0];
    if (a) state.win = { start: Math.max(0, a.cycle - 14), end: a.cycle + 14 };
    else if (g) state.win = { start: Math.max(0, g.start_cycle - 10), end: g.start_cycle + 30 };
    else state.win = { start: 0, end: Math.min(80, data.cycles - 1) };
  }
  $("p-w-start").value = state.win.start;
  $("p-w-end").value = state.win.end;
}

function buildWavePresets(data) {
  const sel = $("p-w-preset");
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
    if (r.rst === 0 && rs !== null) {
      add(`复位段 @${rs}..${r.cycle - 1}`, rs - 10, r.cycle + 18);
      rs = null;
    }
  });
  if (rs !== null) add(`复位段 @${rs}..`, rs - 10, data.cycles - 1);
  // 首个 8 拍错位窗口（前两个 sof）
  const sofs = data.trace.filter((r) => r.a_sof === 1 || r.b_sof === 1)
    .slice(0, 2).map((r) => r.cycle);
  if (sofs.length >= 2) add("首行 8 拍错位：行首→首对", sofs[0] - 4, sofs[1] + 22);
  // 每个配对组
  data.check.observed_groups.forEach((g) => {
    add(`第${g.row}行 配对 @${g.start_cycle}..${g.end_cycle}`,
      g.start_cycle - 14, Math.min(data.cycles - 1, g.end_cycle + 8));
  });
  // 每条告警
  data.check.observed_alarms.forEach((a) => {
    add(`缺行告警 行${a.row} @${a.cycle}（${missText(a.miss)}）`,
      a.cycle - 14, a.cycle + 14);
  });
}

function zoomWave(factor) {
  const { start, end } = state.win;
  const c = (start + end) / 2;
  let n = Math.round((end - start + 1) * factor);
  n = Math.max(8, Math.min(state.result.cycles, n));
  state.win.start = Math.max(0, Math.round(c - n / 2));
  state.win.end = Math.min(state.result.cycles - 1, state.win.start + n - 1);
  if (state.win.end - state.win.start + 1 < n)
    state.win.start = Math.max(0, state.win.end - n + 1);
  $("p-w-start").value = state.win.start;
  $("p-w-end").value = state.win.end;
  renderWave();
}
function panWave(delta) {
  const n = state.win.end - state.win.start + 1;
  state.win.start = Math.max(0, Math.min(state.result.cycles - n, state.win.start + delta));
  state.win.end = state.win.start + n - 1;
  $("p-w-start").value = state.win.start;
  $("p-w-end").value = state.win.end;
  renderWave();
}

function renderWave() {
  if (!state.result) return;
  const svg = $("pair-wave-svg");
  const { start: w0, end: w1 } = state.win;
  const rows = state.result.trace;
  const byCycle = new Map(rows.map((r) => [r.cycle, r]));
  const n = w1 - w0 + 1;
  const W = 1180;
  const plotW = W - ML - MR;
  const cw = plotW / n;
  const H = TOP + LANES.reduce((s, l) => s + l.h + GAP, 0) + 18;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("height", H);
  const x = (c) => ML + (c - w0) * cw;
  const rectW = Math.max(cw - 0.6, 0.8);
  let html = "";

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
      const title = `拍 ${c}：rst=${r.rst} A_sof=${r.a_sof}(行${r.a_row}) A=${hex2(r.a_pix)} | ` +
        `B_sof=${r.b_sof}(行${r.b_row}) B=${hex2(r.b_pix)} | pair_v=${r.pair_valid}` +
        (r.pair_valid ? ` 行${r.pair_row} 列${r.pair_col} A=${hex2(r.pair_a)} B=${hex2(r.pair_b)}` : "") +
        ` | alarm=${r.alarm_valid}` + (r.alarm_valid ? ` 行${r.alarm_row} miss=${r.alarm_miss}` : "");
      let body = "";
      if (lane.key === "rst" && r.rst === 1) {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 2}" width="${rectW}" height="${lane.h - 4}" fill="#ef4444" opacity="0.85"><title>${title}</title></rect>`;
      } else if (lane.key === "asof" && r.a_sof === 1) {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 2}" width="${Math.max(rectW, 4)}" height="${lane.h - 4}" rx="2" fill="#3b82f6"><title>${title}</title></rect>`;
        if (cw >= 11) body += `<text x="${cx + cw / 2}" y="${ly + lane.h / 2 + 3}" text-anchor="middle" font-size="9" font-family="var(--mono)" fill="#fff" pointer-events="none">A${r.a_row}</text>`;
      } else if (lane.key === "bsof" && r.b_sof === 1) {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 2}" width="${Math.max(rectW, 4)}" height="${lane.h - 4}" rx="2" fill="#a855f7"><title>${title}</title></rect>`;
        if (cw >= 11) body += `<text x="${cx + cw / 2}" y="${ly + lane.h / 2 + 3}" text-anchor="middle" font-size="9" font-family="var(--mono)" fill="#fff" pointer-events="none">B${r.b_row}</text>`;
      } else if (lane.key === "apx") {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 2}" width="${rectW}" height="${lane.h - 4}" fill="${gray(r.a_pix)}" stroke="#0b101c" stroke-width="0.3"><title>${title}</title></rect>`;
        if (cw >= 15) body += `<text x="${cx + cw / 2}" y="${ly + lane.h / 2 + 4}" text-anchor="middle" font-size="9" font-family="var(--mono)" fill="${textOnGray(r.a_pix)}" pointer-events="none">${r.a_pix.toString(16).padStart(2, "0")}</text>`;
      } else if (lane.key === "bpx") {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly + 2}" width="${rectW}" height="${lane.h - 4}" fill="${gray(r.b_pix)}" stroke="#0b101c" stroke-width="0.3"><title>${title}</title></rect>`;
        if (cw >= 15) body += `<text x="${cx + cw / 2}" y="${ly + lane.h / 2 + 4}" text-anchor="middle" font-size="9" font-family="var(--mono)" fill="${textOnGray(r.b_pix)}" pointer-events="none">${r.b_pix.toString(16).padStart(2, "0")}</text>`;
      } else if (lane.key === "pair" && r.pair_valid === 1) {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx - 0.5}" y="${ly + 2}" width="${Math.max(cw + 1, rectW)}" height="${lane.h - 4}" rx="2" fill="#22c55e" opacity="0.92"><title>${title}</title></rect>`;
        if (cw >= 11) body += `<text x="${cx + cw / 2}" y="${ly + lane.h / 2 + 3}" text-anchor="middle" font-size="9" font-family="var(--mono)" fill="#052e16" font-weight="700" pointer-events="none">${r.pair_row}:${r.pair_col}</text>`;
      } else if (lane.key === "alarm" && r.alarm_valid === 1) {
        body = `<rect class="wave-col-hit" data-cycle="${c}" x="${cx - 1}" y="${ly}" width="${Math.max(cw + 2, 7)}" height="${lane.h}" rx="3" fill="#f97316" stroke="#fde68a" stroke-width="1"><title>${title}</title></rect>`;
        if (cw >= 10) body += `<text x="${cx + cw / 2}" y="${ly - 2}" text-anchor="middle" font-size="9" font-family="var(--mono)" fill="#fdba74" font-weight="700" pointer-events="none">ALM R${r.alarm_row} m${r.alarm_miss}</text>`;
      }
      html += body;
      if (!body) {
        html += `<rect class="wave-col-hit" data-cycle="${c}" x="${cx}" y="${ly}" width="${rectW}" height="${lane.h}" fill="transparent"><title>${title}</title></rect>`;
      }
    }
    y += lane.h + GAP;
  });

  if (state.selectedCycle !== null && state.selectedCycle >= w0 && state.selectedCycle <= w1) {
    const sx = x(state.selectedCycle);
    html += `<line x1="${sx}" y1="${TOP - 6}" x2="${sx}" y2="${H - 14}" stroke="#fbbf24" stroke-width="1.4" stroke-dasharray="4 3" pointer-events="none"/>`;
  }
  svg.innerHTML = html;
}

document.addEventListener("DOMContentLoaded", init);
