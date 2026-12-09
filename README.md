# 线阵相机补光测光模块 — 单时钟 Verilog + Flask/Icarus 逐拍仿真 + Yosys LUT4 核对

补光控制器依据**上一行**像素亮度分位调灯。本仓库实现单时钟测光模块：
每拍一个 8 位像素、每行 256 个、行首标记 `sof` 随首像素送入；收齐一行后
**6 拍内**（要求 ≤8 拍）回报行号与“从暗到亮第 128 / 第 244 个像素”所在的
高 5 位亮度档（`pixel[7:3]`，32 档），每行仅一次；双直方图乒乓使回报与
下一行接收完全重叠，支持相邻行 **0 空拍背靠背**；同步复位作废所有未回报行，
之后等下一个 `sof` 再接收。

网页可在「连续行」「行中复位」两组样例间选择，由后端实时调用
**Icarus Verilog** 编译仿真，逐拍查看输入、内部流水线与回报，并可下载 VCD；
**Yosys** 已将逻辑映射为 4 输入 LUT，核对无锁存器、最长组合路径 12 级（≤24）。

> 实现细节、实测数据与待补项见 **[DELIVERY.md](DELIVERY.md)**；
> 交付前核对日志在 `artifacts/`。

## 快速开始（Docker Compose，推荐）

```bash
docker compose up --build
# 单通道测光网页：     http://localhost:8000/
# 双波段配对网页（新）： http://localhost:8000/pair
```

- `web` 服务：构建镜像（内含 `iverilog`、`yosys`+`berkeley-abc`、Flask），构建期会自动跑一遍
  **测光 6 场景 + 配对 6 场景仿真核对**与**两个模块的 Yosys 综合核对**；启动后两个页面均可选样例、点“运行 Icarus 仿真”。
- 首页 `/` 保持原测光模块的两组样例与全部端口/回报时序不变；`/pair` 是新增的双波段配对页面，
  可仿真含 **8 拍错位、缺行恢复、中途复位**的连续扫描，逐拍查看两路输入、像素对与缺行告警。
- 可选的综合复核服务（结果写到宿主机 `./artifacts`，同时核对两个模块）：

```bash
docker compose run --rm synth
```

## 本地直接运行（已有 Python 3 与 Icarus Verilog）

```bash
pip install -r requirements.txt
export PATH=/usr/bin:$PATH          # 确保 iverilog/vvp/yosys 在 PATH
bash scripts/run_web_local.sh       # 或：python3 webapp/app.py
# http://localhost:8000
```

命令行一键全量核对（测光 6 场景 + 配对 6 场景仿真、两组波形对照、两个模块 Yosys/深度/锁存器/20 字节核对）：

```bash
bash scripts/run_all.sh
```

仅跑测光某个场景：

```bash
python3 sim/run_check.py continuous      # continuous | mid_reset | random_back2back | gaps | reset_during_report | reset_at_report_cycle
python3 scripts/synth_check.py           # metering.v：Yosys LUT4 综合 + 约束核对
python3 scripts/wave_crosscheck.py       # 两组关键波形窗口对照
```

仅跑配对模块某个场景：

```bash
python3 sim/run_pair_check.py pair_scan          # pair_scan | pair_mid_reset | pair_tight | pair_missing_chain | pair_reset_at_alarm | pair_random
python3 scripts/pair_synth_check.py              # row_pair.v：Yosys LUT4 + 无锁存器 + 路径 + 20 字节暂存核对
```

## 目录结构

```
rtl/metering.v            原单通道测光核心（保持不动：端口与回报时序不变）
rtl/row_pair.v            【新增】双波段配对核心：两路对齐 FIFO（合计 20 字节）+ 配对流 + 缺行告警
sim/vectors.py            测光两组网页样例 + 自检场景的逐拍向量生成与黄金参考模型
sim/tb_trace.v             测光通用逐拍测试台：读 inputs.hex/cycles.txt，产 trace.csv + wave.vcd
sim/run_sim.py            调用 iverilog/vvp、解析 trace、黄金核对（Flask 与 CLI 共用）
sim/run_check.py          测光命令行批量自检入口
sim/pair_vectors.py       【新增】配对场景向量生成 + 协议调度 + row_pair 逐拍黄金镜像
sim/tb_pair.v             【新增】配对逐拍测试台：读 pair_inputs.hex（51bit 打包），产 pair_trace.csv + wave.vcd
sim/run_pair_sim.py       【新增】配对仿真/33 列逐拍核对（Flask 与 CLI 共用）
sim/run_pair_check.py     【新增】配对 6 场景命令行批量自检
sim/pair_fuzz.py          【新增】40 条随机合法时间线差分 fuzz（真实 Icarus + 逐拍核对）
webapp/app.py             Flask 后端：测光 /api/* 与配对 /api/pair/* 路由、/ 与 /pair 页面
webapp/templates/index.html、webapp/static/app.js、style.css   测光逐拍网页（原生 JS，无 CDN）
webapp/templates/pair.html、webapp/static/pair.js              【新增】配对逐拍网页（两路输入/像素对/告警 SVG）
scripts/synth.ys          测光 Yosys 脚本：synth -top metering; abc -lut 4
scripts/synth_check.py    测光 Yosys + JSON 分析：锁存器/LUT 宽度/最长 LUT 路径
scripts/synth_pair.ys     【新增】配对 Yosys 脚本：synth -top row_pair; abc -lut 4
scripts/pair_synth_check.py 【新增】配对综合核对 + 静态像素暂存字节数（≤20）
scripts/wave_crosscheck.py 两组测光波形关键窗口交叉对照，写 artifacts/wave_crosscheck.txt
scripts/run_all.sh        交付前一键核对（5 个阶段，测光+配对）
Dockerfile / docker-compose.yml / requirements.txt / .dockerignore
artifacts/                实测产物：verification_summary.json、pair_verification_summary.json、
                          synth_report.txt、synth_depth.json、pair_synth_report.txt、pair_synth_depth.json、
                          wave_crosscheck.txt、runs/<场景>/ 与 runs/pair_<场景>/ 的 trace.csv|wave.vcd
DELIVERY.md               实现内容 / 实测结果 / 待补项
```

## 模块接口与协议约定

| 端口 | 方向 | 位宽 | 说明 |
|---|---|---|---|
| `clk` | in | 1 | 单时钟，上升沿采样 |
| `rst` | in | 1 | 同步复位，高有效；复位时清空两片直方图与回报流水线，行号归零 |
| `pixel` | in | 8 | 每拍一个像素 |
| `sof` | in | 1 | 行首标记，与该行首像素同拍；复位后须见到 `sof` 才开始接收 |
| `report_valid` | out | 1 | 每行一个单拍回报脉冲；固定在末像素所在拍 `e` 之后第 **6** 拍拉高 |
| `report_row` | out | 16 | 行号，每个复位域从 1 开始 |
| `report_bin128` | out | 5 | 第 128 暗像素所在档（= 该像素 `pixel[7:3]`） |
| `report_bin244` | out | 5 | 第 244 暗像素所在档 |

分位判定：对 32 档直方图求累积计数，取最小的 `b` 使 `cum[b] >= rank`
（名次按 1 基，rank=128/244）。回报延迟 6 ≤ 8，留 2 拍余量。

## 两组网页样例

1. **连续行 `continuous`**：初始复位后 4 行 256 像素背靠背（拍 5–1028）。
   首行构造为 127×`0x00` + 128×`0x28` + 末像素 `0x00`：不计末像素时
   bin128=5，计入后 bin128=0 —— 末像素改变至少一个分位档，可防止“丢末像素”类错误。
   期望回报：`@266 行1 (0,5)`、`@522 行2 (15,30)`、`@778 行3 (16,29)`、`@1034 行4 (2,12)`。
2. **行中复位 `mid_reset`**：首行送 120 像素后在拍 125–129 同步复位（半成品行作废），
   拍 136 见新 `sof`，随后两行背靠背。期望回报：`@397 行1 (15,30)`、`@653 行2 (15,31)`。

网页表格可按“关键拍”过滤、点击波形列定位表格行、下载 VCD 用 GTKWave 查看。

## 综合结果（实测，详见 artifacts/synth_report.txt）

Yosys 0.23 + ABC，`synth -top metering` 后 `abc -lut 4`：

- `$lut` 共 **3471** 个，宽度分布 1 输入×2、2 输入×416、3 输入×1109、4 输入×1944（全部 ≤4）；
- 触发器 **949** 个；锁存器 **0**；`check` 报告 0 problems；
- 自写 JSON 网表图分析：最长组合路径 **12** 个 LUT 级（上限 24）。

---

# 双波段线阵配对模块 `rtl/row_pair.v`（新增）

双波段线阵相机扫钢带时，质检要比对同一位置两个波段的灰度；原测光模块
`metering.v` 只接一路。本次**新增**可综合配对模块 `row_pair.v`，与原测光
模块并存：`rtl/metering.v` 一字未改，其端口、固定 6 拍回报时序、6 个场景
与首页 `/` 网页全部保持原样并仍全绿。配对模块有自己的测试台、黄金模型、
网页 `/pair` 与综合核对。

## 协议与时序约定

两路共用像素时钟 `clk`，每路每拍一个 8 位像素，每行 256 个；行首标记
`x_sof` 与该行首像素同拍，`x_row[15:0]` 是编码器行号（同一物理行两路
行号相同）。记某行 A/B 行首所在拍为 `sA/sB`，较早者 `E=min`、较晚者
`L=max`。

- 同一行至少一路到达；两路都到时 `|sA-sB| ≤ 8`。
- 相邻两行最早行首间隔 `≥ 256`；每路自身相邻行首也 `≥ 256`（256 像素）。
- **像素对**：固定在 `L+2`（较晚行首后的第 2 拍）输出第 0 列，之后每拍
  一对、`pair_col=0..255`，共 256 对，末对在 `L+257`。`pair_valid` 在这
  256 拍连续为高，载荷 `pair_row/pair_col/pair_a/pair_b` 当拍稳定；
  8 拍错位被两个小 FIFO 完全对齐，输出的第 c 对就是两路第 c 列同位置像素。
- **缺行告警**：只有一路到达的行不出像素对；在 `E+9`（最大允许错位
  `E+8` 的下一拍，确认另一路不会再来）产生单拍 `alarm_valid`，
  `alarm_row` 为编码器行号，`alarm_miss` one-hot：`2'b01`=A 缺失（仅 B
  到）、`2'b10`=B 缺失（仅 A 到）。下一行照常配对。
- **同步复位** `rst` 高有效：清空两个对齐 FIFO、接收计数、pending 行与
  配对引擎，未发出的像素对与告警全部作废；复位释放后必须等新的 `x_sof`
  才重新配对（复位拍上输出恒为 0，已有逐拍核对）。
- 输入永不反压：无 `ready/stall`，每拍像素都接收。

## 端口

| 端口 | 方向 | 位宽 | 说明 |
|---|---|---|---|
| `clk` / `rst` | in | 1 | 单时钟；同步复位高有效 |
| `a_sof` / `a_row` / `a_pixel` | in | 1 / 16 / 8 | 波段 A 行首（随首像素）、编码器行号、像素 |
| `b_sof` / `b_row` / `b_pixel` | in | 1 / 16 / 8 | 波段 B 同上 |
| `pair_valid` | out | 1 | 每行 256 拍连续配对有效 |
| `pair_row` | out | 16 | 本行编码器行号（流内稳定） |
| `pair_col` | out | 9 | 列号 0..255 |
| `pair_a` / `pair_b` | out | 8 | 该列对齐后的两路灰度 |
| `alarm_valid` | out | 1 | 缺行告警单拍脉冲 |
| `alarm_row` | out | 16 | 缺行编码器行号 |
| `alarm_miss` | out | 2 | one-hot：bit0=A 缺，bit1=B 缺 |

## 20 字节像素暂存与结构

唯一的像素暂存是两路各一个深度 `FIFO_DEPTH = SKEW_MAX + OUT_DELAY = 10`、
位宽 8 的寄存器阵列 `fifo_a[0:9]`、`fifo_b[0:9]`，合计
`2 × 10 × 8 bit = 20 字节`（`scripts/pair_synth_check.py` 静态解析 RTL
参数并核对）。深度 10 正好覆盖“早到通道最多超前 8 拍 + 输出在晚行首后
第 2 拍”的最大驻留；FIFO 按严格队列顺序存取，即使零间隙、错位角色逐行
互换导致下一行行首在本流末尾 1~2 拍内到达，也由独立的 `run_row` 流上下文
保证末对行号不被新作业覆盖（`pair_tight`/40 个随机 fuzz 用例专门压此角）。
缺行在告警当拍清空本路 FIFO 并丢弃该行剩余像素，缺行的 256 像素不进暂存。
所有时序逻辑均在 `posedge clk` 下赋值，综合后**锁存器 0**。

## 网页 `/pair` 与样例

打开 http://localhost:8000/pair （首页右上角/顶部导航可互跳），两个网页
样例由后端实时调用 Icarus 编译 `rtl/row_pair.v` + `sim/tb_pair.v`：

1. **`pair_scan` 双波段连续扫描（1343 拍）**：行1 两路错位恰好 8 拍
   （A@6、B@14，首对 @16）；行2 错位 0（@272，首对 @274）；行3 仅 A
   到达 → **@543 报行 3、`miss=2`（B 缺）**、无像素对；行4 缺行后恢复、
   错位 8 拍且角色互换（B@796、A@804，首对 @806）；行5 错位 3（首对
   @1065）。网页可逐拍查看 19 列主表与 7 条 SVG 泳道（rst / A 行首 /
   A 灰度 / B 行首 / B 灰度 / 像素对 / 告警），点击波形定位表格、窗口预设
   直达错位/告警/复位窗口，并可下载 VCD。
2. **`pair_mid_reset` 中途复位（907 拍）**：首行 8 拍错位、配对已输出
   74 对（@16..89）时在 **@90..94 插入 5 拍同步复位**，未发对作废；
   复位后行2 同拍配对（@103 起 256 对）、行3 仅 A 到达 **@370 告警
   （缺 B）**、行4 以 8 拍错位（B 先）恢复（@633 起）。

CLI 另有 4 个自检场景：`pair_tight`（8 行零间隙随机错位/角色，压调度
重叠角）、`pair_missing_chain`（缺 A/缺 B 交替）、`pair_reset_at_alarm`
（单拍复位恰好落在告警拍，告警被吞）、`pair_random`（10 行随机长扫描）。
另有 `sim/pair_fuzz.py 40` 对 40 条固定种子的随机合法时间线（随机行数/
在场/错位/间隙/中途复位）做真实仿真差分，全部与黄金镜像逐拍一致；
`bash scripts/run_all.sh` 与 Docker 构建期都会执行该 fuzz。

## 配对模块实测结果（本地 Icarus 11 + Yosys 0.23）

- 6 个命名场景 + 40 个随机 fuzz：RTL 与 `PairReference` 逐拍模型在
  **33 列 × 全拍数**上完全一致；每个完整配对行的 256 对周期/列序/
  行号/逐列像素、每条告警的周期/行号/缺失编码、复位语义全部核对通过
  （`artifacts/pair_verification_summary.json`、
  `artifacts/runs/pair_<场景>/verdict.json`）。
- Yosys `synth -top row_pair; abc -lut 4`：`$lut` 共 **434** 个
  （1 输入×7、2 输入×82、3 输入×97、4 输入×248，全部 ≤4）；触发器
  **429**；锁存器 **0**；`check` 0 problems；最长组合路径 **5** 个 LUT
  级（上限 24）；像素暂存 **20 字节（= 上限）**。详见
  `artifacts/pair_synth_report.txt` / `pair_synth_depth.json`。
- 原测光模块在同一工具链下复现基线结果：6 场景全 PASS、3471 LUT /
  949 FF / 0 锁存 / 深度 12，网页 `/` 的 `continuous` API 回归通过。
