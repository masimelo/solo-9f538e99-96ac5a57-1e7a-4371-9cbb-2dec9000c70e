# 交付报告：线阵相机补光测光模块（单时钟 Verilog + Flask/Icarus + Yosys LUT4）

日期：2026-12-08　工作区：`/workspace`（git 分支 `main`，初始归档提交 `6b0ae1c` 之上的工作区改动）

## 0. 需求对照与结论

| 需求 | 落实情况 | 证据 |
|---|---|---|
| 单时钟可综合 Verilog 测光模块 | `rtl/metering.v`，纯 Verilog-2001，单 `posedge clk`，同步高有效复位 | Yosys 综合通过，`check` 0 problems，0 锁存器 |
| 8bit 像素每拍一个、每行 256、`sof` 随首像素 | 测试台逐拍打包 `{rst,sof,pixel}`；RTL 以 `sof` 启动行、`pix_cnt` 计 256 | 6 个场景 trace 逐拍对齐核对 |
| 收齐后 8 拍内回报行号 + 两个亮度档，每行一次 | 固定 **e+6** 拍单拍脉冲（e=末像素拍），载荷 `report_row/bin128/bin244` | 全部回报延迟实测均为 6；脉冲宽度均 1 拍 |
| 档位=像素高 5 位；第 128/244 暗像素所在档 | `bin = pixel[7:3]`（32 档）；直方图累积计数 ≥ 名次判定（1 基） | 黄金模型独立重算，全部一致 |
| 回报期间照常接收下一行；相邻行可 0 空拍 | 双 32×9 直方图乒乓；行末翻转 bank，e+1 即收下一行首像素 | continuous 窗口拍 260→261 背靠背；回报@266 时第二行已收到第 7 像素 |
| 同步复位作废所有未回报行，等下一个 `sof` | 复位分支清两片直方图/树寄存器/流水线/行号；`rx_active=0` 直到 `sof` | `mid_reset` 行中复位；另含回报窗口内复位、复位覆盖回报拍两个边界场景 |
| 连续行样例：计入首行末像素改变至少一个分位档 | 首行故意构造为末像素使 bin128 5→0 | `pivotal.ok=true`，`changed_bins=["bin128"]` |
| Docker Compose 启动 Flask 网页 | `Dockerfile` + `docker-compose.yml`（web 服务 8000；可选 synth profile） | YAML 校验通过；应用在本机以同等工具链实测 |
| 网页选连续行/行中复位，调用 Icarus 仿真，逐拍查看输入和回报 | Flask `/api/simulate/<sample>` 实时跑 `iverilog+vvp`；页面含核对清单、回报表、SVG 波形、1043/662 行逐拍表、VCD 下载 | 两个 POST 均 HTTP 200、核对全过；静态资源 200；VCD 下载 200 |
| Yosys 映射 4 输入 LUT、无锁存器、最长组合路径 ≤24 级 | `synth -top metering; abc -lut 4`；自研 JSON 网表深度分析 | **3471 个 LUT（全部 ≤4 输入）、949 FF、0 latch、最长 12 级** |
| 交付前对照两组波形与综合结果 | `scripts/wave_crosscheck.py` 输出 `artifacts/wave_crosscheck.txt`；`run_all.sh` 一键复跑 | `ALL_PASS=True`；综合四项约束 PASS |

**总体结论：功能、时序、复位语义、样例关键性质与综合约束全部实测通过。**

---

## 1. 实现内容

### 1.1 模块接口（`rtl/metering.v`）

```verilog
module metering #(parameter integer ROW_PIXELS = 256) (
    input  wire        clk,
    input  wire        rst,           // 同步复位，高有效
    input  wire [7:0]  pixel,         // 每拍一个 8bit 像素
    input  wire        sof,           // 行首标记，与首像素同拍
    output reg         report_valid,  // 每行一个单拍回报脉冲
    output reg  [15:0] report_row,    // 行号（每个复位域从 1 开始）
    output reg  [4:0]  report_bin128, // 第128暗像素档 = 该像素 pixel[7:3]
    output reg  [4:0]  report_bin244  // 第244暗像素档
);
```

题目未规定具体端口名/握手，这里采用自解释的流式接口；`report_valid` 为单拍 strobe，
载荷在该拍稳定。若评测方提供固定测试台，仅需做端口名/位宽映射，算法与时序不变。

### 1.2 微架构

1. **乒乓直方图**：`hist0[0:31]`、`hist1[0:31]`，每档 9bit（计数 0..256）。
   `acc_sel` 指示当前行写入 bank；行末（第 256 像素所在沿）锁存作业 bank 并翻转
   `acc_sel`，因此下一行（可能下一拍就到）写入另一片已清空的 bank，
   分位计算与下一行采集真正并行。
2. **分层求和树（组合）**：对每片直方图生成 2/4/8/16 像素对齐块的平衡加法树
   `tree2/tree4/tree8/tree16`，供二分搜索每一步直接选“左半块和”。
3. **树和注册拍**：行末后第 1 拍把作业 bank 的树和锁入 `qt2/qt4/qt8/qt16`，
   把 `hist Q → 多级加法 → 搜索` 的长组合路径切断；这是深度仅 12 级的关键。
4. **5 步二进制位搜索**：在 32 档上按 MSB→LSB 逐位确定名次所在档，
   每步维护 `{base[4:0], rem[8:0]}`，用 `rem <= left_sum` 决定左右半；
   两个名次（128/244）并行两套状态、同一流水线节拍。
5. **固定 6 拍回报调度**（e = 末像素被采样的上升沿序号）：

| 拍 | 动作 |
|---|---|
| `e` | 采样第 256 个像素并写入当前 bank（末像素同沿计入）；启动流水线 `q_tick<=0`，锁存 `q_bank/job_row` 与初始名次；`acc_sel` 翻转；接收状态回到等 `sof` |
| `e+1` | `q_tick=0`：锁存分层树和（此时直方图已含末像素）。背靠背时同沿采样下一行 `sof`+首像素，写入另一 bank |
| `e+2` | 搜索第 0 步，半块 16（选 `qt16[base[4]]`） |
| `e+3` | 第 1 步，半块 8（`qt8[base[4:3]]`） |
| `e+4` | 第 2 步，半块 4（`qt4[base[4:2]]`） |
| `e+5` | 第 3 步，半块 2（`qt2[base[4:1]]`） |
| `e+6` | 第 4 步（半块 1，直接读 `hist[base]`）得最终档；`report_valid<=1`、载荷锁存；清空已扫描 bank 供隔行复用；流水线空闲 |
| `e+7` | `report_valid` 默认赋值拉低 → 严格单拍脉冲 |

延迟 6 ≤ 8，余量 2 拍；每拍组合逻辑只含“一级加法树（仅树锁存拍）”或
“选择+比较+减法”，综合后最长 12 LUT 级。

6. **复位语义**：唯一时序 always 的 `if (rst)` 分支清空两片直方图、全部树寄存器、
   接收/流水线/回报寄存器与 `row_id`；`rx_active=0`。复位期间及释放后的无 `sof`
   周期，像素一律忽略；见到 `sof` 才把该像素作为新行首写入 `acc_sel`（复位后为 0）。
   复位优先于一切（包括预定回报拍），因此回报窗口内复位会取消尚未发出的回报。

### 1.3 验证体系（`sim/`，Python 黄金模型 + Icarus）

- `sim/vectors.py`：逐拍 `(rst,sof,pixel)` 向量构造器与协议级参考模型
  （32 档直方图、累积名次判定、按 e+6 调度回报、复位窗口取消）。
  内置 6 个场景：网页两组 `continuous`/`mid_reset`，以及
  `random_back2back`（6 行随机背靠背）、`gaps`（行间 11 拍空闲）、
  `reset_during_report`（回报窗口内复位）、`reset_at_report_cycle`（复位恰好覆盖回报拍）。
- `sim/tb_trace.v`：读 `inputs.hex`（10bit 打包字）与 `cycles.txt`，
  t=0 驱动第 0 向量、negedge 驱动后续，每个上升沿后 #1 写 `trace.csv`
  （16 列：输入 + `bin/rx_active/pix_cnt/acc_sel/row_id/job_row/q_act/q_tick`
  + 回报四端口），并 dump `wave.vcd`（DUT 作用域）。
- `sim/run_sim.py`：编译（`iverilog -g2001 -Wall`）→ `vvp` → 解析 trace →
  20/14 项等自动核对（拍数、逐拍输入对齐、单拍脉冲、与黄金逐条精确一致、
  延迟 ≤8 且等于 6、档位独立重算、复位语义、首行末像素关键性质）。
- `sim/run_check.py`：批量入口，产物落 `artifacts/runs/<场景>/`
  （`trace.csv`、`wave.vcd`、`verdict.json`、输入/日志），汇总
  `artifacts/verification_summary.json`。
- `scripts/wave_crosscheck.py`：把两组波形的关键窗口摘录成
  `artifacts/wave_crosscheck.txt` 并断言关键节拍。

### 1.4 网页与 Docker

- `webapp/app.py`（Flask）：
  - `GET /` 页面；`GET /api/health`（返回 iverilog/yosys 版本）；
  - `GET /api/samples` 样例元数据与期望；
  - `POST /api/simulate/<name>` **每次在独立临时目录实时调用 Icarus**，
    返回完整逐拍 trace、逐项核对结论、`run_id`；
  - `GET /api/vcd/<run_id>` 下载当次 `wave.vcd`；
  - `GET /api/synth` 读取综合核对 JSON/报告。
- 前端 `webapp/templates/index.html` + `static/app.js` + `style.css`：
  原生 JS/CSS，**无 CDN/外部依赖**；样例卡片选择、运行状态与耗时、
  PASS/FAIL 核对清单、关键性质高亮、回报表（档位 chip + 数值范围）、
  SVG 波形（rst/sof/亮度灰阶/q_tick 流水线/回报五泳道，支持缩放/平移/预设/点击定位）、
  15 列逐拍表（关键拍过滤、回报跳转、行点击与波形联动）、VCD 下载、综合结果面板。
- `Dockerfile`（`python:3.12-slim-bookworm` + apt `iverilog`/`yosys`，
  pip 装 Flask；构建期执行 `run_check.py` 与 `synth_check.py` 自验证并生成
  `/app/artifacts`）；`docker-compose.yml` 提供 `web`（8000 端口）与
  可选 `synth` profile（挂载 `./artifacts` 重跑综合）；`.dockerignore` 排除
  `.git`、`artifacts/`、`__pycache__`。

### 1.5 综合与路径深度方法

`scripts/synth.ys`：`read_verilog rtl/metering.v → synth -top metering →
abc -lut 4 → check → stat → write_json artifacts/metering_lut4.json`。
`scripts/synth_check.py` 解析 JSON：

- 统计 `$lut` 数量与掩码宽度分布（要求 ≤4）、`$_DFF*` 数量、`$*LATCH*` 数量，
  并汇总 Yosys `check` 的 problem 数；
- 以整数网号建图：主输入与触发器 Q 为深度 0 起点，主输出与触发器全部
  非时钟输入脚（D/E/R，保守）为终点；每个 `$lut` 计 1 级，记忆化求最长路径
  并回溯单元序列；断言 `latch==0`、宽度 ≤4、`max_depth≤24`，写
  `artifacts/synth_depth.json` 与 `synth_report.txt`，失败返回非零。

---

## 2. 实测结果（本机已真实执行）

### 2.1 工具链

沙箱无 root/Docker，故以 Debian bookworm 官方包的用户态解包方式取得与
Docker 镜像内**同源同版本**的工具（`deb.debian.org`，`dpkg-deb -x`）：

- Icarus Verilog `11.0 (stable)`（`iverilog`/`vvp`，包 `iverilog_11.0-1.1+b1`）；
- Yosys `0.23 (git sha1 7ce5011c24b)` + `berkeley-abc 1.01+20221019git70cb339`
  （包 `yosys_0.23-6`、`berkeley-abc_...-4`）；
- Python 3.11.2 + Flask 3.1.3（pip 装到用户目标目录，`PYTHONPATH` 注入）；
- 目标 Docker 基镜 `python:3.12-slim-bookworm` 经 apt 安装的 iverilog/yosys
  即上述 bookworm 版本；`docker-compose.yml` 已用 PyYAML 校验。

一键脚本 `bash scripts/run_all.sh` 退出码 **0**，日志：
`artifacts/verification_log.txt`、`wave_crosscheck_log.txt`、`synth_log.txt`。

### 2.2 六场景仿真 + 黄金核对（`artifacts/verification_summary.json`，all_pass=true）

| 场景 | 拍数 | 回报数 | 结果 | 说明 |
|---|---:|---:|---|---|
| `continuous`（网页样例1） | 1043 | 4 | PASS（20 项） | 4 行背靠背；首行末像素关键 |
| `mid_reset`（网页样例2） | 662 | 2 | PASS（14 项） | 行中复位 5 拍 + 恢复后 2 行 |
| `random_back2back` | 1551 | 6 | PASS | 6 行确定性 LCG 随机背靠背 |
| `gaps` | 818 | 3 | PASS | 行间 11 拍空闲，等待 sof 逻辑正确 |
| `reset_during_report` | 539 | 1 | PASS | 首行回报窗口内复位→取消；恢复行重新编号 1 |
| `reset_at_report_cycle` | 540 | 1 | PASS | 复位恰好落在预定回报拍 e+6→回报取消 |

所有场景：trace 行数=向量数、逐拍输入完全一致、`report_valid` 均为单拍脉冲、
回报周期/行号/档位与黄金模型逐条相等、每条延迟=6 且 ≤8。

### 2.3 两组规定样例的回报（实测 trace）

**连续行**（行起点/末点/回报拍）：

| 行 | sof 拍 | 末像素 e | 回报 r=e+6 | row | bin128 | bin244 |
|---:|---:|---:|---:|---:|---:|---:|
| 1（关键构造） | 5 | 260 | **266** | 1 | **0** | 5 |
| 2（ramp 0..255） | 261 | 516 | 522 | 2 | 15（像素127=0x7F） | 30（像素243=0xF3） |
| 3（LCG） | 517 | 772 | 778 | 3 | 16 | 29 |
| 4（200×0x10+56×0x60） | 773 | 1028 | 1034 | 4 | 2 | 12 |

首行末像素关键核对（`artifacts/runs/continuous/verdict.json`）：
不计末像素（前 255）→ `(bin128=5, bin244=5)`；计入末像素 `0x00` →
`(bin128=0, bin244=5)`；**bin128 由 5 变 0**，满足“至少改变一个分位档”。
若 RTL 漏掉末像素，该样例必报 bin128=5 而被检查器捕获。

**行中复位**：

| 事件 | 拍 | 实测 |
|---|---|---|
| 半成品行（ramp 前 120 像素） | 5..124 | `pix_cnt` 到 120，无回报 |
| 同步复位段 | 125..129 | trace 中 `rx_active=0,q_act=0,row_id=0,report_valid=0` |
| 复位后等待 | 130..135 | 无 sof，像素被忽略 |
| 新行 A 的 sof | 136 | `sof=1,pixel=0x0B,row_id` 重新从 1 |
| 回报 A | 397（e=391+6） | `report_valid=1, row=1, (15,30)` |
| 背靠背行 B 的 sof | 392 | 与 A 相邻 0 空拍 |
| 回报 B | 653（e=647+6） | `row=2, (15,31)` |

波形关键窗口摘录见 `artifacts/wave_crosscheck.txt`
（含拍 258–268 与 123–137、390–399 的完整信号列）；VCD：
`artifacts/runs/continuous/wave.vcd`（51 KB）、`artifacts/runs/mid_reset/wave.vcd`（39 KB）。

背靠背重叠的直接证据（continuous trace 节选）：拍 260 末像素 `0x00` 当沿
`acc_sel 0→1、q_tick=0`；拍 261 即第二行 `sof=1,pixel=0x00` 写入 bank1、
`q_tick=1`（树锁存）；拍 266 回报 `(1,0,5)` 时第二行 `pix_cnt=6` 仍在接收。

### 2.4 网页端实测（本机启动 `webapp/app.py`，Flask 3.1.3）

- `GET /api/health` → `{"iverilog":"Icarus Verilog version 11.0 ...","yosys":"Yosys 0.23 ...","vvp":true}`；
- `GET /` 与 `/static/app.js`（19.5 KB）、`/static/style.css`（9.6 KB）均 200；
  `node --check webapp/static/app.js` 通过；
- `POST /api/simulate/continuous` → HTTP 200，215 KB JSON，1043 行 trace，
  `check.pass=true`，20 项全 OK，4 条回报与上表一致，`run_id` 已登记；
- `POST /api/simulate/mid_reset` → HTTP 200，137 KB，662 行，14 项全 OK，2 条回报一致；
- `GET /api/vcd/<run_id>` → HTTP 200，`application/x-cdlink`，下载 VCD 头部为
  `$date ... 2026` 当次仿真新文件；
- `POST /api/simulate/nope` → 404 与中文错误；
- 本机实测底层 `iverilog` 编译约 12 ms、`vvp` 仿真约 23 ms（设计很小），
  网页 POST 端到端约 40–60 ms。
- **真实 DOM 冒烟（jsdom 24 + Node 22，加载运行中的页面并执行 app.js）**：
  23/23 项通过，覆盖两张样例卡片、点击运行、核对清单（20/14 项）、
  回报表周期/延迟列（如 `第 1 行 260 266 6 拍 ✓`）、逐拍表行数（1043/662）、
  SVG 波形图元数（连续窗口 207 个）、关键拍过滤（1043→32→恢复）、
  `focusCycle` 波形↔表格联动、复位红行、VCD 链接，且无 window error /
  console.error。该冒烟曾暴露并修复两处前后端契约问题（API 精简字段与
  前端期望的 `end_cycle/report_cycle/row_id` 不一致；无关键性质场景返回
  空 `pivotal={}` 导致前端崩溃），修复后全部通过。

### 2.5 Yosys LUT4 综合实测（`artifacts/synth_report.txt` / `synth_depth.json`）

```
LUT 单元总数             : 3471
LUT 宽度分布(输入数:个数): {1: 2, 2: 416, 3: 1109, 4: 1944}   # 全部 <=4
触发器单元数             : 949
锁存器单元数             : 0
Yosys check 问题数       : {'metering': 0}
未映射为 LUT 的组合单元  : 无（最终网表只有 $lut 与 $_DFF*）
最长组合路径 LUT 级数    : 12 (上限 24)   # 回溯 12 个 $lut
约束核对                 : 无锁存 PASS / 宽度<=4 PASS / 深度<=24 PASS / 总体 PASS
```

Yosys 日志 `artifacts/synth_yosys.log` 中 ABC 明确输出
`ABC RESULTS: $lut cells: 3471`；两次 `check`（synth 内与脚本中）均
`Found and reported 0 problems`。深度分析把触发器使能/复位脚也列为终点，
故 12 级是偏保守的口径。

---

## 3. 交付文件清单

```
rtl/metering.v                     核心模块（本次新增）
sim/__init__.py, vectors.py, tb_trace.v, run_sim.py, run_check.py
webapp/app.py, templates/index.html, static/app.js, static/style.css
scripts/synth.ys, synth_check.py, wave_crosscheck.py, run_all.sh, run_web_local.sh
Dockerfile, docker-compose.yml, requirements.txt, .dockerignore, .gitignore
README.md, DELIVERY.md
artifacts/                         实测证据（summary/report/depth/log、runs/* 波形与 trace）
```

## 4. 待补项 / 已知限制（如实说明）

1. **未在本机真正运行 Docker**：该沙箱没有 `docker`/`docker compose` 二进制与守护进程，
   当前用户无 sudo。因此 `docker compose up --build` 尚未在本环境执行；已做到：
   compose YAML 语法校验通过；Dockerfile 所用 bookworm 包版本与本机用户态实测的
   iverilog 11.0 / yosys 0.23 / ABC 完全相同；Dockerfile 构建期执行的两条命令
   （`sim/run_check.py`、`scripts/synth_check.py`）已由 `run_all.sh` 全量跑通；
   Flask 应用已用同版本 Flask 在本机实际起服务并打通全部 API。**需在有 Docker 的
   评测/交付环境执行一次 `docker compose up --build` 做最终冒烟**（构建期自检若失败
   会直接导致 build 失败，这是刻意的快速反馈）。
2. **未做真实浏览器（Chromium/Firefox）的像素级截图回归**：沙箱无浏览器；
   已用 jsdom 执行真实 app.js 完成 23 项 DOM/交互冒烟（见 2.4，全过），
   `node --check` 与 API 链路也已验证；SVG 实际渲染外观与平滑滚动建议在
   有浏览器的环境人工/Playwright 再确认一次。
3. **接口为按题意自定义**：题目没有给出固定端口名/握手/行号位宽，本设计采用
   `report_valid` 单拍 strobe + 16bit 行号的直观协议；若评测自带固定 Testbench，
   需做端口适配（核心时序与核对模型可直接复用）。
4. **样例为确定性合成向量**，未接真实线阵相机的帧有效/像素有效流与物理时序；
   行号 16bit（65535 行回绕，演示无影响）。产品化时可加像素 valid、跨帧缓冲与
   更宽行号/时间戳。
5. **路径深度为自研网表图口径**（`$lut` 级数，含 FF 控制脚保守终点），
   未额外跑 Yosys `sta`/厂商 STA；12 vs 24 余量充足，后续可在目标工艺库下补时序约束。
6. 网页仿真在系统临时目录运行，VCD 经 `run_id` 下载，临时目录不自动清理
   （单次约几十 KB，演示规模无影响）；Flask 使用内置开发服务器，正式部署可换
   gunicorn/waitress（`requirements.txt` 可追加）。
7. 工作区改动目前在 git `main` 工作区**未提交**（按约定未主动创建 commit）；
   如需归档可执行 `git add -A && git commit`。

## 5. 复现实验

```bash
# 方式 A：Docker（推荐交付方式）
docker compose up --build
# 浏览器 http://localhost:8000 → 选择样例 → 运行 Icarus 仿真 → 查看逐拍表/波形/下载 VCD

# 方式 B：本机工具链
bash scripts/run_all.sh
cat artifacts/synth_report.txt artifacts/wave_crosscheck.txt artifacts/verification_summary.json
```

---

# 6. 增量交付：双波段配对模块 `rtl/row_pair.v`（本次需求）

在不改动原测光模块 `rtl/metering.v`（端口、固定 e+6 回报时序、6 场景、首页
`/` 网页全部保留且仍全绿）的前提下，新增双波段同位置灰度配对能力与配套
仿真/网页/Docker 接入。

## 6.1 需求条款 → 实现/核对对照

| 需求 | 实现 | 证据 |
|---|---|---|
| 可综合 Verilog 配对模块，保留原测光端口与回报时序 | 新增 `rtl/row_pair.v`（Verilog-2001，单时钟同步复位）；`rtl/metering.v` 一字未改，`sim/run_check.py` 6 场景仍 ALL_PASS，`/` 网页 API 回归通过 | `artifacts/verification_summary.json`、`artifacts/synth_report.txt` |
| 两路共像素时钟，每路每拍 8 位，每行 256，行首带编码器行号 | 端口 `a_sof/a_row[15:0]/a_pixel`、`b_sof/b_row/b_pixel`；TB 用 51bit 打包字逐拍驱动 | `sim/tb_pair.v`、`sim/pair_vectors.py` |
| 同行至少一路到；两路都到时行首差 ≤8 | 调度器 `plan_placements` 强制 `skew∈[0,8]`；RTL pending 窗口 9 拍；核对器逐条校验 | `run_pair_sim.validate_scenario_protocol` 全部 OK |
| 相邻两行最早行首 ≥256 拍 | 调度下界 `cursor=earliest+256+gap`，并额外强制每路自身行首间隔 ≥256；核对器渲染向量复算 | pair_scan/tight/random 等输出“行首间隔 ≥256”项全 OK（跨复位边界单独豁免并注明） |
| 较晚行首后第 2 拍起输出带行号像素对，每拍一对共 256 | `launch` 装 `start_cnt=2`，`L+2` kick 输出 col0，引擎连续 256 拍；固定时序 `pair_start=L+2` | 每个完整组“首对=@L+2”“256 对像素按列精确一致”核对 OK |
| 缺一路不出对；先到行首后第 9 拍报行号+缺失通道；下一行照常 | pending 超时在 `E+9` 发单拍 `alarm_valid`，`alarm_miss` one-hot（1=A缺/2=B缺），当拍清 FIFO 并丢弃余像素；后续行正常 | pair_scan 行3 @543 miss=2；missing_chain 3 告警交替；mid_reset 行3 @370 |
| 像素暂存合计 ≤20 字节；输入不停顿；无锁存器 | 两路各 10×8bit 对齐 FIFO（=20B，静态解析参数核对）；无反压；Yosys 锁存器 0、check 0 problems | `artifacts/pair_synth_report.txt`、`pair_synth_depth.json` |
| 同步复位作废未发对与告警，等新行首 | 复位分支清全部状态/存储；复位拍输出恒 0；mid_reset 在配对中复位（74 对后截断）、reset_at_alarm 吞掉 @289 告警 | pair_mid_reset、pair_reset_at_alarm PASS；jsdom/API 实测 |
| 网页仿真含 8 拍错位+缺行恢复的连续扫描，可选中途复位，逐拍查看两路输入/像素对/告警 | 新页面 `/pair`（`pair.html`+`pair.js`，原生 JS）：两张样例卡 pair_scan / pair_mid_reset；33 列逐拍表、7 泳道 SVG、预设窗口、点击定位、VCD 下载；后端 `/api/pair/*` 实时调 Icarus | jsdom 冒烟 0 JS 错误（42 核对项/1343 行/301 rect）；Flask API 实测 |
| Docker Compose 启动网页 | 原 `web` 服务即同一 Flask 应用，新增 `/pair` 路由与静态资源；Dockerfile 构建期追加配对 6 场景+fuzz+pair 综合；compose `synth` 服务同时综合两模块 | `Dockerfile`、`docker-compose.yml`、`scripts/run_all.sh` |

## 6.2 微架构要点

- 两个深度 10 的字节 FIFO（`fifo_a/fifo_b`，合计 20 字节）做队列对齐：
  早到通道最大驻留 = 错位 8 + 输出延迟 2 = 10；严格 FIFO 顺序保证按列配对。
- pending 行跟踪器（`pend_v/pend_row/pend_ch/pend_age`）识别“同拍双 sof”
  与“8 拍内晚到匹配”，9 拍超时判缺路并产生告警；告警优先级高于配对。
- 启动倒计时 + 输出引擎：`L` 拍 launch 锁存行号、装倒计时；`L+2` kick
  输出第 0 对；独立 `run_row` 流上下文保证零间隙、错位角色互换导致下一行
  launch 落在本流末尾 1~2 拍内时，末对行号不被改写（tight/fuzz 覆盖）。
- 复位为最高优先级同步复位，清空 FIFO 阵列与全部控制/输出寄存器。

## 6.3 实测结果（本机真实执行）

- 工具链：因沙箱无 root/无 docker 守护，从 Debian bookworm 池解包
  `iverilog_11.0-1.1+b1`、`yosys_0.23-6`、`berkeley-abc_...-4` 到
  `/home/node/eda-local/usr`（与 Dockerfile apt 版本同源；`run_pair_sim._tool`
  本就内置该前缀兜底）。Flask 3.1.3 经用户态 pip 安装后真实起服务。
- 配对 6 场景 `python3 sim/run_pair_check.py`：**PAIR_ALL_PASS=True**；
  RTL trace 与 `PairReference` 逐拍镜像在 33 列 × 全拍数完全一致，
  核对项全部 OK（42 项/样例量级）。关键事件：
  - pair_scan（1343 拍）：配对行 1@16..271、2@274..529、4@806..1061、
    5@1065..1320（各 256 对）；告警 行3 @543 miss=2（B 缺）。
  - pair_mid_reset（907 拍）：行1 残组 @16..89 共 74 对后被 @90..94
    复位截断；行2 @103..358、行4 @633..888 完整；告警 行3 @370 miss=2。
  - pair_reset_at_alarm：@289 单拍复位恰覆盖预定告警，告警 0 条，
    复位后行3 @299..554 正常 256 对。
- 随机差分 `python3 sim/pair_fuzz.py 40`：**fails=0/40**（固定种子，
  含随机双/单通道、0..8 错位、角色互换、零间隙、随机中途复位）。
- Yosys pair 综合：LUT 434（1/2/3/4 输入分别 7/82/97/248），FF 429，
  锁存器 0，check `{row_pair: 0}`，最长组合路径 5 LUT 级（≤24），
  像素暂存 20/20 字节，总体 PASS（`artifacts/pair_synth_depth.json`）。
- 全量 `bash scripts/run_all.sh` 五阶段退出码 0：测光 ALL_PASS、
  配对 PAIR_ALL_PASS、波形对照 ALL_PASS、两个综合总体 PASS。
- 网页：Flask 实际启动后 `/`、`/pair` 均 HTTP 200；`/api/pair/samples`、
  `/api/pair/synth`、POST `/api/pair/simulate/pair_scan|pair_mid_reset`
  （check.pass=true）、`/api/pair/vcd/<id>`（VCD 161KB）全部实测通过；
  jsdom 加载真实 pair.html/pair.js 跑完整交互，**0 JS 错误**。

## 6.4 本次新增/修改文件

```
新增 rtl/row_pair.v                 配对核心（20 字节 FIFO、配对流、缺行告警）
新增 sim/pair_vectors.py            场景/调度器/打包 + PairReference 逐拍黄金镜像
新增 sim/tb_pair.v                  配对逐拍测试台（33 列 pair_trace.csv + wave.vcd）
新增 sim/run_pair_sim.py            编译/运行/33 列核对/事件提取（Flask 与 CLI 共用）
新增 sim/run_pair_check.py          配对 6 场景批量自检 + pair_verification_summary.json
新增 sim/pair_fuzz.py               40 条随机合法时间线差分 fuzz
新增 scripts/synth_pair.ys          row_pair 的 Yosys LUT4 脚本
新增 scripts/pair_synth_check.py    配对综合/锁存/深度 + 静态 20 字节暂存核对
新增 webapp/templates/pair.html    /pair 页面
新增 webapp/static/pair.js          配对逐拍表/SVG 波形/事件表/综合面板逻辑
修改 webapp/app.py                  新增 /pair 与 /api/pair/* 路由、health 扩展
修改 webapp/static/style.css        导航、事件网格、A/B/配对/告警泳道与行样式
修改 webapp/templates/index.html    顶部加入 /pair 导航
修改 Dockerfile                     构建期追加配对 6 场景 + fuzz + pair 综合
修改 docker-compose.yml             web 注释/导航说明；synth 服务同时综合两模块
修改 scripts/run_all.sh             扩为 5 阶段（含配对核对与 fuzz）
修改 README.md                      新增配对章节、命令、目录与实测数据
新增 artifacts/pair_*、artifacts/runs/pair_*   配对实测证据
```

## 6.5 仍存在的环境性限制（与第 4 节一致，如实说明）

1. 本沙箱仍无 docker 二进制/守护与 root，`docker compose up --build`
   未在本机执行；但 Dockerfile 中新增的每条命令均已用同源工具链在本机
   真实跑通，compose YAML 与 Flask 路由已验证，需在有 Docker 的环境做
   一次最终 `docker compose up --build` 冒烟。
2. 前端用 jsdom 做了 DOM/交互级冒烟（0 错误），未做真实浏览器像素截图；
   SVG 几何计数与数据绑定已按拍核对，外观建议在浏览器人工确认。
3. 配对端口名/打包格式为本任务自定义（题目未给固定 TB）；若评测自带
   固定 testbench，`row_pair` 的时序/协议可直接复用，仅需端口适配。

