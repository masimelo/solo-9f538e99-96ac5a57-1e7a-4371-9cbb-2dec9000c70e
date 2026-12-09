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
# 浏览器打开 http://localhost:8000
```

- `web` 服务：构建镜像（内含 `iverilog`、`yosys`、Flask），构建期会自动跑一遍
  全部仿真核对与 Yosys 综合核对；启动后即可在网页选样例、点“运行 Icarus 仿真”。
- 可选的综合复核服务（结果写到宿主机 `./artifacts`）：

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

命令行一键全量核对（6 个场景仿真 + 两组波形对照 + Yosys 综合/深度核对）：

```bash
bash scripts/run_all.sh
```

仅跑某个场景：

```bash
python3 sim/run_check.py continuous      # continuous | mid_reset | random_back2back | gaps | reset_during_report | reset_at_report_cycle
python3 scripts/synth_check.py           # Yosys LUT4 综合 + 约束核对
python3 scripts/wave_crosscheck.py       # 两组关键波形窗口对照
```

## 目录结构

```
rtl/metering.v            核心可综合 Verilog-2001 模块（单时钟、同步复位）
sim/vectors.py            两组网页样例 + 自检场景的逐拍向量生成与黄金参考模型
sim/tb_trace.v             通用逐拍测试台：读 inputs.hex/cycles.txt，产 trace.csv + wave.vcd
sim/run_sim.py            调用 iverilog/vvp、解析 trace、黄金核对（Flask 与 CLI 共用）
sim/run_check.py          命令行批量自检入口
webapp/app.py             Flask 后端（/api/samples /api/simulate/<n> /api/vcd/<id> /api/synth）
webapp/templates/index.html、webapp/static/app.js、style.css   逐拍查看网页（原生 JS，无 CDN 依赖）
scripts/synth.ys          Yosys 脚本：synth -top metering; abc -lut 4
scripts/synth_check.py    跑 Yosys + 解析 JSON：锁存器/LUT 宽度/最长 LUT 路径
scripts/wave_crosscheck.py 两组波形关键窗口交叉对照，写 artifacts/wave_crosscheck.txt
scripts/run_all.sh        交付前一键核对
Dockerfile / docker-compose.yml / requirements.txt / .dockerignore
artifacts/                实测产物：verification_summary.json、synth_report.txt、
                          synth_depth.json、wave_crosscheck.txt、runs/<场景>/trace.csv|wave.vcd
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
