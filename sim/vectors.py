#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
vectors.py — 测光模块的样例向量生成与协议级黄金参考模型。

所有样例都是逐拍的 (rst, sof, pixel) 序列，打包成 10bit 字
    word = (rst << 9) | (sof << 8) | pixel
由 sim/tb_trace.v 通过 $readmemh("inputs.hex") 读入。

两组网页必选样例：
  continuous ：复位后 4 行背靠背（行之间 0 空拍）。首行被特意构造为
               “计入第 256 个（末）像素后，第 128 档发生改变”。
  mid_reset ：第一行收到一半时插入同步复位，复位释放后等待 sof，
               再连续接收两行。

另有若干 CLI 自检场景（随机背靠背、行间有空拍、回报窗口内复位等）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple, Dict, Any

ROW_LEN = 256
BIN_BITS = 5          # 亮度档取像素高 5 位 pixel[7:3]
BIN_SHIFT = 8 - BIN_BITS   # 右移 3 位
BIN_COUNT = 1 << BIN_BITS          # 32 档
RANK_DARK = 128                    # 从暗到亮 1 基名次
RANK_BRIGHT = 244
REPORT_LATENCY = 6                 # 与 rtl/metering.v 的固定延迟一致（末像素后第 6 拍）


def bin_of(pixel: int) -> int:
    return (pixel >> BIN_SHIFT) & (BIN_COUNT - 1)


def quantile_bins(pixels: List[int],
                  ranks: Tuple[int, int] = (RANK_DARK, RANK_BRIGHT)
                  ) -> Tuple[int, int]:
    """按高 5 位分档的直方图，返回各名次像素所在档（1 基名次，累积计数判定）。"""
    hist = [0] * BIN_COUNT
    for p in pixels:
        hist[bin_of(p)] += 1
    out = []
    for rank in ranks:
        cum = 0
        found = BIN_COUNT - 1
        for b, c in enumerate(hist):
            cum += c
            if cum >= rank:
                found = b
                break
        out.append(found)
    return (out[0], out[1])


def lcg_bytes(n: int, seed: int) -> List[int]:
    """确定性 LCG，生成看起来像线阵数据的 8 位像素。"""
    state = seed & 0xFFFFFFFF
    out = []
    for _ in range(n):
        state = (state * 1103515245 + 12345) & 0xFFFFFFFF
        out.append((state >> 16) & 0xFF)
    return out


def craft_first_row() -> List[int]:
    """
    首行关键构造（256 像素）：
      前 255 个 = 127 个 0x00(档0) + 128 个 0x28(=40, 档5)
      第 256 个（末像素）= 0x00(档0)
    不计末像素：档0 累计 127 < 128，第 128 名落在档5；
    计入末像素：档0 累计 128 >= 128，第 128 名落在档0。
    => 末像素使 report_bin128 由 5 变 0，至少一个分位档改变。
    """
    row = [0x00] * 127 + [0x28] * 128 + [0x00]
    assert len(row) == ROW_LEN
    return row


@dataclass
class RowSpec:
    epoch: int
    row_id: int
    start: int          # 首像素（sof）所在拍号
    end: int            # 末像素所在拍号 = start + 255
    pixels: List[int]
    bins: Tuple[int, int]


@dataclass
class Scenario:
    name: str
    title: str
    description: str
    words: List[int]
    rows: List[RowSpec] = field(default_factory=list)
    reset_segments: List[Tuple[int, int]] = field(default_factory=list)  # 含端点
    expected_reports: List[Dict[str, Any]] = field(default_factory=list)
    pivotal: Dict[str, Any] = field(default_factory=dict)

    @property
    def cycles(self) -> int:
        return len(self.words)

    def packed_line(self, k: int) -> str:
        return "%03X" % (self.words[k] & 0x3FF)


class TimelineBuilder:
    """逐拍构造 (rst, sof, pixel)，并记录行/复位段元数据。"""

    def __init__(self) -> None:
        self.rst: List[int] = []
        self.sof: List[int] = []
        self.px: List[int] = []
        self.rows: List[RowSpec] = []
        self.reset_segments: List[Tuple[int, int]] = []
        self.epoch = 0
        self.row_counter = 0
        self._reset_start = None

    def _emit(self, r: int, s: int, p: int) -> int:
        idx = len(self.rst)
        self.rst.append(r & 1)
        self.sof.append(s & 1)
        self.px.append(p & 0xFF)
        return idx

    def reset(self, n: int, pixel: int = 0x00) -> "TimelineBuilder":
        start = len(self.rst)
        for _ in range(n):
            self._emit(1, 0, pixel)
        end = len(self.rst) - 1
        self.reset_segments.append((start, end))
        # 复位域切换：行号清零，旧行全部作废
        self.epoch += 1
        self.row_counter = 0
        return self

    def idle(self, n: int, pixel: int = 0x00) -> "TimelineBuilder":
        for _ in range(n):
            self._emit(0, 0, pixel)
        return self

    def partial_row(self, pixels: List[int]) -> "TimelineBuilder":
        """以 sof 开头但不凑满 256 的行（用于行中复位场景）。"""
        assert 1 <= len(pixels) < ROW_LEN
        start = len(self.rst)
        for j, p in enumerate(pixels):
            self._emit(0, 1 if j == 0 else 0, p)
        self.row_counter += 1  # 该 SOF 已分配行号，但行不会完成/回报
        return self

    def full_row(self, pixels: List[int]) -> "TimelineBuilder":
        assert len(pixels) == ROW_LEN
        start = len(self.rst)
        for j, p in enumerate(pixels):
            self._emit(0, 1 if j == 0 else 0, p)
        end = len(self.rst) - 1
        self.row_counter += 1
        bins = quantile_bins(pixels)
        self.rows.append(RowSpec(
            epoch=self.epoch,
            row_id=self.row_counter,
            start=start, end=end,
            pixels=list(pixels), bins=bins,
        ))
        return self

    def words(self) -> List[int]:
        return [(self.rst[k] << 9) | (self.sof[k] << 8) | self.px[k]
                for k in range(len(self.rst))]


def _schedule_reports(b: TimelineBuilder, latency: int = REPORT_LATENCY
                     ) -> List[Dict[str, Any]]:
    """
    协议级参考：每个完整行在 end+latency 拍回报；
    若 end+1 .. end+latency 之间出现任何同步复位拍，则该行作废、不回报。
    （复位拍以输入 rst=1 的沿为准；RTL 中复位优先级最高。）
    """
    reset_cycles = set()
    for a, z in b.reset_segments:
        reset_cycles.update(range(a, z + 1))

    reports = []
    for row in b.rows:
        fire = row.end + latency
        cancelled = any((k in reset_cycles) for k in range(row.end + 1, fire + 1))
        if not cancelled and fire < len(b.rst) + 8:
            reports.append({
                "epoch": row.epoch,
                "row_id": row.row_id,
                "start_cycle": row.start,
                "end_cycle": row.end,
                "report_cycle": fire,
                "bin128": row.bins[0],
                "bin244": row.bins[1],
            })
    return reports


def _pivotal_info(row1_pixels: List[int]) -> Dict[str, Any]:
    full = quantile_bins(row1_pixels)
    without_last = quantile_bins(row1_pixels[:-1])
    changed = []
    if without_last[0] != full[0]:
        changed.append("bin128")
    if without_last[1] != full[1]:
        changed.append("bin244")
    return {
        "last_pixel": row1_pixels[-1],
        "last_pixel_bin": bin_of(row1_pixels[-1]),
        "bin128_without_last": without_last[0],
        "bin244_without_last": without_last[1],
        "bin128_with_last": full[0],
        "bin244_with_last": full[1],
        "changed_bins": changed,
        "ok": len(changed) >= 1,
    }


def build_continuous() -> Scenario:
    b = TimelineBuilder()
    b.reset(3)                 # 上电同步复位
    b.idle(2)                  # 复位释放后等待 sof
    row1 = craft_first_row()
    row2 = list(range(256))    # 线性 ramp：每档恰好 8 个
    row3 = lcg_bytes(256, 0x12345678)
    row4 = [0x10] * 200 + [0x60] * 56
    b.full_row(row1)           # 拍 5..260
    b.full_row(row2)           # 拍 261..516（与上一行背靠背）
    b.full_row(row3)           # 拍 517..772
    b.full_row(row4)           # 拍 773..1028
    b.idle(14)                 # 收尾，覆盖最后一行回报
    return Scenario(
        name="continuous",
        title="连续行（4 行背靠背）",
        description="复位后 4 个 256 像素行首尾相接、行间无空拍；"
                    "首行末像素是第 128 档的分界像素，计入后 bin128 由 5 变 0。",
        words=b.words(), rows=b.rows, reset_segments=b.reset_segments,
        expected_reports=_schedule_reports(b),
        pivotal=_pivotal_info(row1),
    )


def build_mid_reset() -> Scenario:
    b = TimelineBuilder()
    b.reset(3)                 # 初始复位
    b.idle(2)
    partial = list(range(120)) # 第一行只送 120 像素（拍 5..124）
    b.partial_row(partial)
    b.reset(5)                 # 行中同步复位：未完成行及任何未回报行作废（拍125..129）
    b.idle(6)                  # 复位后等待下一个 sof（拍130..135）
    row_a = [(i * 37 + 11) & 0xFF for i in range(256)]
    row_b = lcg_bytes(256, 0xDEADBEEF)
    b.full_row(row_a)          # 拍 136..391，复位域内第 1 行
    b.full_row(row_b)          # 拍 392..647，背靠背第 2 行
    b.idle(14)                 # 拍 648..661
    return Scenario(
        name="mid_reset",
        title="行中复位",
        description="第一行接收 120 像素后插入 5 拍同步复位，半成品行作废；"
                    "复位释放并等待 sof 后重新开始，连续接收两行并分别回报行号 1、2。",
        words=b.words(), rows=b.rows, reset_segments=b.reset_segments,
        expected_reports=_schedule_reports(b),
    )


def build_random_back2back() -> Scenario:
    b = TimelineBuilder()
    b.reset(2)
    b.idle(1)
    seeds = [0x11111111, 0x22222222, 0x33333333, 0x44444444, 0x55555555, 0x66666666]
    for s in seeds:
        b.full_row(lcg_bytes(256, s))
    b.idle(12)
    return Scenario(
        name="random_back2back",
        title="自检：6 行随机背靠背",
        description="CLI 自检场景：6 行确定性随机数据背靠背。",
        words=b.words(), rows=b.rows, reset_segments=b.reset_segments,
        expected_reports=_schedule_reports(b),
    )


def build_gaps() -> Scenario:
    b = TimelineBuilder()
    b.reset(2)
    b.idle(3)
    for seed in (0x01020304, 0x04030201, 0xABCDEF01):
        b.full_row(lcg_bytes(256, seed))
        b.idle(11)             # 行间有空拍，模块应回到等 sof
    b.idle(12)
    return Scenario(
        name="gaps",
        title="自检：行间有空拍",
        description="CLI 自检场景：行与行之间插入 11 拍空闲。",
        words=b.words(), rows=b.rows, reset_segments=b.reset_segments,
        expected_reports=_schedule_reports(b),
    )


def build_reset_during_report() -> Scenario:
    """首行收齐后第 1..3 拍插入复位（处于 6 拍回报窗口内），该回报必须被作废。"""
    b = TimelineBuilder()
    b.reset(3)                 # 拍 0..2 初始复位
    b.idle(2)                  # 拍 3..4 等待 sof
    row1 = lcg_bytes(256, 0x77777777)
    b.full_row(row1)           # 拍 5..260（start=5, end=260），预定回报拍 266
    # 行结束后下一拍即复位：拍 261..263 = end+1..end+3，冲掉分位流水线
    b.reset(3)
    b.idle(5)                  # 拍 264..268，复位释放后等待 sof
    row2 = lcg_bytes(256, 0x88888888)
    b.full_row(row2)           # start=269, end=524，新复位域行号 1，回报拍 530
    b.idle(14)
    return Scenario(
        name="reset_during_report",
        title="自检：回报窗口内复位",
        description="CLI 自检场景：一行收齐后、回报脉冲发出前插入同步复位，"
                    "尚未回报的行作废；复位后新行重新从行号 1 开始。",
        words=b.words(), rows=b.rows, reset_segments=b.reset_segments,
        expected_reports=_schedule_reports(b),
    )


def build_reset_at_report_cycle() -> Scenario:
    """复位仅在预定回报拍 e+6 当拍有效：复位优先级最高，回报不得出现。"""
    b = TimelineBuilder()
    b.reset(2)                 # 拍 0..1
    b.idle(2)                  # 拍 2..3
    row1 = craft_first_row()
    b.full_row(row1)           # start=4, end=259, 预定回报拍 fire=265
    # 行结束后补 5 个空闲拍（end+1..end+5 = 拍 260..264），
    # 使随后的 1 拍复位恰好落在 fire=end+6=265。
    b.idle(5)
    b.reset(1)                 # 拍 265：与预定 report_valid 同拍，复位生效
    b.idle(6)                  # 拍 266..271
    row2 = list(range(256))
    b.full_row(row2)           # start=272, end=527, 回报拍 533
    b.idle(12)
    return Scenario(
        name="reset_at_report_cycle",
        title="自检：复位覆盖回报拍",
        description="CLI 自检场景：单个同步复位拍恰好落在首行预定回报时刻，"
                    "该回报被复位取消；随后恢复的行正常回报。",
        words=b.words(), rows=b.rows, reset_segments=b.reset_segments,
        expected_reports=_schedule_reports(b),
    )


SCENARIO_BUILDERS = {
    "continuous": build_continuous,
    "mid_reset": build_mid_reset,
    "random_back2back": build_random_back2back,
    "gaps": build_gaps,
    "reset_during_report": build_reset_during_report,
    "reset_at_report_cycle": build_reset_at_report_cycle,
}

# 网页只开放两组规定样例
WEB_SAMPLES = ["continuous", "mid_reset"]


def get_scenario(name: str) -> Scenario:
    if name not in SCENARIO_BUILDERS:
        raise KeyError(f"unknown scenario {name!r}; have {list(SCENARIO_BUILDERS)}")
    return SCENARIO_BUILDERS[name]()


def sample_meta() -> List[Dict[str, Any]]:
    out = []
    for name in WEB_SAMPLES:
        sc = get_scenario(name)
        out.append({
            "name": sc.name,
            "title": sc.title,
            "description": sc.description,
            "cycles": sc.cycles,
            "reports": len(sc.expected_reports),
            "expected": sc.expected_reports,
            "pivotal": sc.pivotal,
        })
    return out


if __name__ == "__main__":
    import json
    for nm in SCENARIO_BUILDERS:
        sc = get_scenario(nm)
        print(f"== {nm}: cycles={sc.cycles} rows={len(sc.rows)} "
              f"expected_reports={len(sc.expected_reports)}")
        for r in sc.expected_reports:
            print("   ", r)
        if sc.pivotal:
            print("    pivotal:", json.dumps(sc.pivotal, ensure_ascii=False))
