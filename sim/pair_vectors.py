#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pair_vectors.py — 双波段配对模块 row_pair.v 的样例向量生成与协议级黄金模型。

所有样例都是逐拍的 51bit 打包字：
    word = {rst(1), a_sof(1), b_sof(1),
            a_row[15:0], b_row[15:0], a_pixel[7:0], b_pixel[7:0]}
由 sim/tb_pair.v 通过 $readmemh("pair_inputs.hex") 读入（每行 13 个十六进制位）。

包含：
  - 网页必选样例 pair_scan      ：8 拍错位（含角色互换）+ 缺一路告警 + 恢复；
  - 网页必选样例 pair_mid_reset ：错位扫描中途复位（复位时正在输出像素对），
                                   复位后新行正常配对/缺行；
  - CLI 自检场景：tight（零间隙、错位/角色随机，压行尾重叠角）、
    missing_chain（连续缺路交替）、reset_at_alarm（复位恰好落在告警拍）、
    random（确定性随机长扫描）。

PairReference 是 rtl/row_pair.v 的逐拍 Python 镜像（同样的 FIFO 队列、
pending 超时、启动倒计时与输出引擎），check_pair_trace 用它对 trace.csv
做整行逐列比对。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any, Tuple

ROW_LEN = 256
SKEW_MAX = 8
OUT_DELAY = 2          # 较晚行首后第 2 拍输出首对
ALARM_DELAY = 9        # 先到行首后第 9 拍告警
FIFO_DEPTH = SKEW_MAX + OUT_DELAY   # 10 字节/路，两路合计 20 字节

# alarm_miss one-hot
MISS_A = 0b01          # 通道 A 缺失（只有 B 到达）
MISS_B = 0b10          # 通道 B 缺失（只有 A 到达）


def lcg_bytes(n: int, seed: int) -> List[int]:
    """确定性 LCG，生成看起来像线阵灰度的 8 位像素。"""
    state = seed & 0xFFFFFFFF
    out = []
    for _ in range(n):
        state = (state * 1103515245 + 12345) & 0xFFFFFFFF
        out.append((state >> 16) & 0xFF)
    return out


def ramp_bytes(n: int = ROW_LEN) -> List[int]:
    return [c & 0xFF for c in range(n)]


def pack_word(rst: int, a_sof: int, b_sof: int, a_row: int, b_row: int,
              a_px: int, b_px: int) -> int:
    return (((rst & 1) << 50) | ((a_sof & 1) << 49) | ((b_sof & 1) << 48) |
            ((a_row & 0xFFFF) << 32) | ((b_row & 0xFFFF) << 16) |
            ((a_px & 0xFF) << 8) | (b_px & 0xFF))


def unpack_word(w: int) -> Dict[str, int]:
    return {
        "rst": (w >> 50) & 1,
        "a_sof": (w >> 49) & 1,
        "b_sof": (w >> 48) & 1,
        "a_row": (w >> 32) & 0xFFFF,
        "b_row": (w >> 16) & 0xFFFF,
        "a_pix": (w >> 8) & 0xFF,
        "b_pix": w & 0xFF,
    }


@dataclass
class ChanSegment:
    """某一路的一段行数据：从 start 拍开始，row_id 为编码器行号，
    pixels 长度 <=256（<256 表示复位前的半成品行）。"""
    ch: str               # 'A' or 'B'
    start: int
    row_id: int
    pixels: List[int]


@dataclass
class Placement:
    row_id: int
    kind: str             # 'both' | 'A'（只 A 到）| 'B'（只 B 到）
    a_start: Optional[int]
    b_start: Optional[int]
    skew: int
    early: Optional[str]   # 'A'/'B'（both 时）
    a_pix: Optional[List[int]]
    b_pix: Optional[List[int]]

    @property
    def earliest(self) -> int:
        return min(s for s in (self.a_start, self.b_start) if s is not None)

    @property
    def latest(self) -> Optional[int]:
        ss = [s for s in (self.a_start, self.b_start) if s is not None]
        return max(ss) if ss else None


@dataclass
class PairScenario:
    name: str
    title: str
    description: str
    words: List[int]
    placements: List[Placement] = field(default_factory=list)
    reset_segments: List[Tuple[int, int]] = field(default_factory=list)  # 含端点
    features: List[str] = field(default_factory=list)
    web: bool = False

    @property
    def cycles(self) -> int:
        return len(self.words)


def plan_placements(specs: List[Dict[str, Any]], t0: int) -> List[Placement]:
    """
    按协议界把物理行排到全局拍轴上：
      - 相邻行最早行首间隔 >= 256（再叠加 gap）；
      - 每路自身相邻行首间隔 >= 256（256 像素）；
      - 同行两路错位 <= SKEW_MAX。
    spec: {row_id?, kind:'both'|'A'|'B', skew, early, gap, a_pix,b_pix,seed...}
    """
    free_a = t0          # A 路下一行最早可开始拍
    free_b = t0
    cursor = t0          # 下一行最早行首的下界（相邻行 >=256）
    placements: List[Placement] = []

    for i, sp in enumerate(specs):
        kind = sp["kind"]
        rid = sp.get("row_id", i + 1)
        gap = int(sp.get("gap", 0))
        a_pix = sp.get("a_pix")
        b_pix = sp.get("b_pix")

        if kind == "both":
            d = int(sp.get("skew", 0))
            assert 0 <= d <= SKEW_MAX
            early = sp.get("early", "A")
            if early == "A":
                # A 早 E，B 晚 E+d；E 要满足四个下界
                e = max(cursor, free_a, free_b - d, t0)
                s_a, s_b = e, e + d
            else:
                e = max(cursor, free_b, free_a - d, t0)
                s_b, s_a = e, e + d
            placements.append(Placement(
                rid, "both", s_a, s_b, d, early, a_pix, b_pix))
            free_a = s_a + ROW_LEN
            free_b = s_b + ROW_LEN
            cursor = min(s_a, s_b) + ROW_LEN + gap
        elif kind == "A":
            s_a = max(cursor, free_a, t0)
            placements.append(Placement(rid, "A", s_a, None, 0, None,
                                        a_pix, None))
            free_a = s_a + ROW_LEN
            cursor = s_a + ROW_LEN + gap
        elif kind == "B":
            s_b = max(cursor, free_b, t0)
            placements.append(Placement(rid, "B", None, s_b, 0, None,
                                        None, b_pix))
            free_b = s_b + ROW_LEN
            cursor = s_b + ROW_LEN + gap
        else:
            raise ValueError(f"bad kind {kind!r}")
    return placements


def render_timeline(segments: List[ChanSegment],
                    reset_segments: List[Tuple[int, int]],
                    horizon_tail: int = 24) -> Tuple[List[int], List[Tuple[int, int]]]:
    """把行段与复位段渲染成逐拍打包字；返回 words 与归一化复位段。"""
    horizon = 0
    for seg in segments:
        horizon = max(horizon, seg.start + len(seg.pixels))
    for a, z in reset_segments:
        horizon = max(horizon, z + 1)
    horizon += horizon_tail

    rst = [0] * horizon
    a_sof = [0] * horizon
    b_sof = [0] * horizon
    a_row = [0] * horizon
    b_row = [0] * horizon
    a_px = [0] * horizon
    b_px = [0] * horizon

    norm_resets: List[Tuple[int, int]] = []
    for a, z in reset_segments:
        a, z = max(0, a), min(horizon - 1, z)
        if a <= z:
            norm_resets.append((a, z))
            for c in range(a, z + 1):
                rst[c] = 1

    for seg in segments:
        assert 0 <= seg.start < horizon
        for j, p in enumerate(seg.pixels):
            c = seg.start + j
            if c >= horizon:
                raise AssertionError("segment exceeds horizon")
            if seg.ch == "A":
                a_px[c] = p & 0xFF
                if j == 0:
                    a_sof[c] = 1
                    a_row[c] = seg.row_id & 0xFFFF
            else:
                b_px[c] = p & 0xFF
                if j == 0:
                    b_sof[c] = 1
                    b_row[c] = seg.row_id & 0xFFFF

    words = [pack_word(rst[c], a_sof[c], b_sof[c], a_row[c], b_row[c],
                       a_px[c], b_px[c]) for c in range(horizon)]
    return words, norm_resets


#------------------------------------------------------------------------------
# 网页样例 1：连续扫描 —— 8 拍错位 + 缺行恢复
#------------------------------------------------------------------------------
def build_pair_scan() -> PairScenario:
    # 初始复位 3 拍 + 空闲 3 拍 -> 首行最早行首 t0=6
    resets = [(0, 2)]
    specs = [
        # 行1：A 早、B 晚 8 拍（题述 8 拍错位）；A 用斜坡便于逐列核对
        {"row_id": 1, "kind": "both", "skew": 8, "early": "A", "gap": 10,
         "a_pix": ramp_bytes(), "b_pix": lcg_bytes(ROW_LEN, 0xB101)},
        # 行2：两路同拍（错位 0）
        {"row_id": 2, "kind": "both", "skew": 0, "early": "A", "gap": 6,
         "a_pix": lcg_bytes(ROW_LEN, 0xA202), "b_pix": lcg_bytes(ROW_LEN, 0xB202)},
        # 行3：只有 A 到达 -> 报“B 缺失”，无像素对
        {"row_id": 3, "kind": "A", "gap": 6,
         "a_pix": lcg_bytes(ROW_LEN, 0xA303)},
        # 行4：恢复配对，角色互换（B 早、A 晚 8 拍）
        {"row_id": 4, "kind": "both", "skew": 8, "early": "B", "gap": 6,
         "a_pix": lcg_bytes(ROW_LEN, 0xA404), "b_pix": lcg_bytes(ROW_LEN, 0xB404)},
        # 行5：小错位 3 拍
        {"row_id": 5, "kind": "both", "skew": 3, "early": "A", "gap": 12,
         "a_pix": lcg_bytes(ROW_LEN, 0xA505), "b_pix": lcg_bytes(ROW_LEN, 0xB505)},
    ]
    placements = plan_placements(specs, t0=6)
    segs: List[ChanSegment] = []
    for p in placements:
        if p.a_start is not None and p.a_pix is not None:
            segs.append(ChanSegment("A", p.a_start, p.row_id, p.a_pix))
        if p.b_start is not None and p.b_pix is not None:
            segs.append(ChanSegment("B", p.b_start, p.row_id, p.b_pix))
    words, norm_resets = render_timeline(segs, resets, horizon_tail=24)
    return PairScenario(
        name="pair_scan",
        title="双波段连续扫描（8 拍错位 + 缺行恢复）",
        description="上电复位后 5 个物理行：行1 两路行首错位恰好 8 拍（A 先）；"
                    "行2 同拍对齐；行3 仅 A 路到达，在先到行首后第 9 拍报行号 3、"
                    "缺失通道 B，且不产生像素对；行4 缺行后立即恢复，错位 8 拍且"
                    "角色互换（B 先）；行5 错位 3 拍。配对首对固定在较晚行首后第 2 拍。",
        words=words, placements=placements, reset_segments=norm_resets,
        features=["8拍错位", "角色互换", "缺一路告警", "缺行恢复", "错位0/3"],
        web=True,
    )


#------------------------------------------------------------------------------
# 网页样例 2：中途复位（复位时行1 配对流正在输出），复位后恢复
#------------------------------------------------------------------------------
def build_pair_mid_reset() -> PairScenario:
    resets: List[Tuple[int, int]] = [(0, 2), (90, 94)]
    segs: List[ChanSegment] = []

    # 复位 0..2；空闲 3..5。行1（编码器行号 1）为 8 拍错位的半成品行：
    #   A 段 6..89 共 84 像素（行首 @6）；B 段 14..89 共 76 像素（行首 @14）。
    # 配对在 @16 开始，到 @89 已输出 74 对；@90..94 同步复位把未发对作废。
    segs.append(ChanSegment("A", 6, 1, lcg_bytes(84, 0xCAFE01)))
    segs.append(ChanSegment("B", 14, 1, lcg_bytes(76, 0xCAFE02)))

    # 复位 90..94；复位后空闲 95..100 -> 新扫描 t1=101，编码器行号继续 2..4
    specs = [
        {"row_id": 2, "kind": "both", "skew": 0, "early": "A", "gap": 4,
         "a_pix": lcg_bytes(ROW_LEN, 0x2222), "b_pix": lcg_bytes(ROW_LEN, 0x2223)},
        # 行3：只有 A -> 报 B 缺失
        {"row_id": 3, "kind": "A", "gap": 6,
         "a_pix": lcg_bytes(ROW_LEN, 0x3333)},
        # 行4：恢复，B 早 A 晚 8 拍
        {"row_id": 4, "kind": "both", "skew": 8, "early": "B", "gap": 10,
         "a_pix": lcg_bytes(ROW_LEN, 0x4444), "b_pix": lcg_bytes(ROW_LEN, 0x4445)},
    ]
    placements = plan_placements(specs, t0=101)
    for p in placements:
        if p.a_start is not None and p.a_pix is not None:
            segs.append(ChanSegment("A", p.a_start, p.row_id, p.a_pix))
        if p.b_start is not None and p.b_pix is not None:
            segs.append(ChanSegment("B", p.b_start, p.row_id, p.b_pix))

    words, norm_resets = render_timeline(segs, resets, horizon_tail=20)
    return PairScenario(
        name="pair_mid_reset",
        title="中途复位（配对输出中复位）+ 缺行恢复",
        description="首行 8 拍错位、已开始输出像素对时，在拍 90..94 插入 5 拍同步"
                    "复位：尚未发出的像素对与 pending 告警全部作废；复位释放并等"
                    "到新行首后，行2 同拍配对、行3 仅 A 到达报缺 B、行4 以 8 拍"
                    "错位（B 先）恢复正常配对。",
        words=words, placements=placements, reset_segments=norm_resets,
        features=["中途复位", "作废未发对", "复位后恢复", "缺行告警"],
        web=True,
    )


#------------------------------------------------------------------------------
# CLI 自检场景
#------------------------------------------------------------------------------
def build_pair_tight() -> PairScenario:
    """8 行全配对、零额外间隙、错位/先后随机：压行尾与下一行行首相接的角。"""
    resets = [(0, 2)]
    specs: List[Dict[str, Any]] = []
    rng_state = 0x1234ABCD
    for i in range(8):
        rng_state = (rng_state * 1103515245 + 12345) & 0xFFFFFFFF
        d = (rng_state >> 8) % (SKEW_MAX + 1)
        early = "A" if ((rng_state >> 16) & 1) else "B"
        specs.append({
            "row_id": i + 1, "kind": "both", "skew": d, "early": early,
            "gap": 0,
            "a_pix": lcg_bytes(ROW_LEN, 0x1000 + i * 7),
            "b_pix": lcg_bytes(ROW_LEN, 0x2000 + i * 13),
        })
    placements = plan_placements(specs, t0=5)
    segs = []
    for p in placements:
        segs.append(ChanSegment("A", p.a_start, p.row_id, p.a_pix))
        segs.append(ChanSegment("B", p.b_start, p.row_id, p.b_pix))
    words, rr = render_timeline(segs, resets, horizon_tail=30)
    return PairScenario("pair_tight", "自检：8 行零间隙随机错位",
                        "CLI 压力场景：所有行两路都到，错位 0..8、早到角色随机、"
                        "行间无空闲，覆盖配对流尾与下一行行首重叠的调度角。",
                        words, placements, rr, ["零间隙", "随机错位"])


def build_pair_missing_chain() -> PairScenario:
    """缺路交替：both / 只A / 只B / both / 只A / both，告警与恢复交替。"""
    resets = [(0, 2)]
    specs = [
        {"row_id": 1, "kind": "both", "skew": 8, "early": "A", "gap": 4,
         "a_pix": lcg_bytes(256, 1), "b_pix": lcg_bytes(256, 2)},
        {"row_id": 2, "kind": "A", "gap": 4, "a_pix": lcg_bytes(256, 3)},
        {"row_id": 3, "kind": "B", "gap": 4, "b_pix": lcg_bytes(256, 4)},
        {"row_id": 4, "kind": "both", "skew": 8, "early": "B", "gap": 4,
         "a_pix": lcg_bytes(256, 5), "b_pix": lcg_bytes(256, 6)},
        {"row_id": 5, "kind": "A", "gap": 4, "a_pix": lcg_bytes(256, 7)},
        {"row_id": 6, "kind": "both", "skew": 2, "early": "A", "gap": 10,
         "a_pix": lcg_bytes(256, 8), "b_pix": lcg_bytes(256, 9)},
    ]
    placements = plan_placements(specs, t0=5)
    segs = []
    for p in placements:
        if p.a_start is not None:
            segs.append(ChanSegment("A", p.a_start, p.row_id, p.a_pix))
        if p.b_start is not None:
            segs.append(ChanSegment("B", p.b_start, p.row_id, p.b_pix))
    words, rr = render_timeline(segs, resets, horizon_tail=24)
    return PairScenario("pair_missing_chain", "自检：缺路交替与连续恢复",
                        "CLI 场景：缺 A / 缺 B 交替出现，每次告警后下一行照常配对。",
                        words, placements, rr, ["缺路交替", "多次告警"])


def build_pair_reset_at_alarm() -> PairScenario:
    """单个同步复位拍恰好落在某缺行的 E+9 告警拍：告警必须被复位吞掉。"""
    resets = [(0, 2), (289, 289)]
    segs: List[ChanSegment] = []
    # 行1：8 拍错位完整行（A@6 B@14），配对 @16..271
    p1 = plan_placements([
        {"row_id": 1, "kind": "both", "skew": 8, "early": "A", "gap": 0,
         "a_pix": ramp_bytes(), "b_pix": lcg_bytes(256, 0x77)},
    ], t0=6)[0]
    segs.append(ChanSegment("A", p1.a_start, 1, p1.a_pix))
    segs.append(ChanSegment("B", p1.b_start, 1, p1.b_pix))
    # 行2：只 A 的半成品前缀（A@280，9 像素 280..288）；预定告警 @289，
    # 而 @289 恰为 1 拍同步复位 -> 告警作废。
    segs.append(ChanSegment("A", 280, 2, lcg_bytes(9, 0x88)))
    # 复位后空闲 290..296；行3：同拍完整恢复行 @297
    p3 = plan_placements([
        {"row_id": 3, "kind": "both", "skew": 0, "early": "A", "gap": 0,
         "a_pix": lcg_bytes(256, 0x99), "b_pix": lcg_bytes(256, 0xAA)},
    ], t0=297)[0]
    segs.append(ChanSegment("A", p3.a_start, 3, p3.a_pix))
    segs.append(ChanSegment("B", p3.b_start, 3, p3.b_pix))
    words, rr = render_timeline(segs, resets, horizon_tail=18)
    return PairScenario("pair_reset_at_alarm", "自检：复位覆盖缺行告警拍",
                        "CLI 场景：复位单拍恰好落在缺行预定告警周期，告警不得出现；"
                        "复位后新行正常配对。",
                        words, [], rr, ["复位覆盖告警"])


def build_pair_random() -> PairScenario:
    """确定性随机长扫描：随机在场/错位/间隙，中间在行间空隙插入一段复位。"""
    rng = 0xC0FFEE
    specs: List[Dict[str, Any]] = []
    for i in range(10):
        rng = (rng * 1103515245 + 12345) & 0xFFFFFFFF
        roll = rng % 3
        if roll == 0:
            kind = "both"
            d = (rng >> 4) % (SKEW_MAX + 1)
            early = "A" if ((rng >> 12) & 1) else "B"
            specs.append({"row_id": i + 1, "kind": kind, "skew": d,
                          "early": early, "gap": (rng >> 20) % 8,
                          "a_pix": lcg_bytes(256, 0x3000 + i),
                          "b_pix": lcg_bytes(256, 0x4000 + i)})
        elif roll == 1:
            specs.append({"row_id": i + 1, "kind": "A", "gap": (rng >> 20) % 8,
                          "a_pix": lcg_bytes(256, 0x5000 + i)})
        else:
            specs.append({"row_id": i + 1, "kind": "B", "gap": (rng >> 20) % 8,
                          "b_pix": lcg_bytes(256, 0x6000 + i)})
    placements = plan_placements(specs, t0=5)
    segs = []
    for p in placements:
        if p.a_start is not None:
            segs.append(ChanSegment("A", p.a_start, p.row_id, p.a_pix))
        if p.b_start is not None:
            segs.append(ChanSegment("B", p.b_start, p.row_id, p.b_pix))
    # 复位恢复由 pair_mid_reset / pair_reset_at_alarm 专门覆盖；
    # 本场景保持纯随机连续扫描，用于大规模错位/缺路压力。
    words, rr = render_timeline(segs, [(0, 2)], horizon_tail=30)
    return PairScenario("pair_random", "自检：确定性随机长扫描",
                        "CLI 场景：10 行随机双/单通道、随机错位与间隙，"
                        "覆盖各种行首相位与缺路组合。",
                        words, placements, rr, ["随机", "长扫描"])


PAIR_SCENARIO_BUILDERS = {
    "pair_scan": build_pair_scan,
    "pair_mid_reset": build_pair_mid_reset,
    "pair_tight": build_pair_tight,
    "pair_missing_chain": build_pair_missing_chain,
    "pair_reset_at_alarm": build_pair_reset_at_alarm,
    "pair_random": build_pair_random,
}

WEB_PAIR_SAMPLES = ["pair_scan", "pair_mid_reset"]


def get_pair_scenario(name: str) -> PairScenario:
    if name not in PAIR_SCENARIO_BUILDERS:
        raise KeyError(f"unknown pair scenario {name!r}; "
                       f"have {list(PAIR_SCENARIO_BUILDERS)}")
    return PAIR_SCENARIO_BUILDERS[name]()


#------------------------------------------------------------------------------
# 逐拍黄金参考模型（rtl/row_pair.v 的行为镜像）
#------------------------------------------------------------------------------
TRACE_KEYS = [
    "cycle", "rst", "a_sof", "a_row", "a_pix", "b_sof", "b_row", "b_pix",
    "pair_valid", "pair_row", "pair_col", "pair_a", "pair_b",
    "alarm_valid", "alarm_row", "alarm_miss",
    "pend_v", "pend_row", "pend_ch", "pend_age", "start_cnt", "eng_v", "eng_col",
    "wr_a", "rd_a", "wr_b", "rd_b", "rx_a", "cnt_a", "skip_a",
    "rx_b", "cnt_b", "skip_b",
]


def _wrap_ptr(p: int) -> int:
    return 0 if p == FIFO_DEPTH - 1 else p + 1


class PairReference:
    """按 trace.csv 的 cycle 对齐方式逐拍镜像 row_pair。"""

    def __init__(self, words: List[int]):
        self.words = words
        self.reset()

    def reset(self) -> None:
        self.pend_v = 0
        self.pend_row = 0
        self.pend_ch = 0
        self.pend_age = 0
        self.start_cnt = 0
        self.eng_row = 0
        self.run_row = 0
        self.eng_v = 0
        self.eng_col = 0
        self.pair_valid = 0
        self.pair_row = 0
        self.pair_col = 0
        self.pair_a = 0
        self.pair_b = 0
        self.alarm_valid = 0
        self.alarm_row = 0
        self.alarm_miss = 0
        self.mem_a = [0] * FIFO_DEPTH
        self.mem_b = [0] * FIFO_DEPTH
        self.wr_a = self.rd_a = 0
        self.wr_b = self.rd_b = 0
        self.rx_a = self.rx_b = 0
        self.cnt_a = self.cnt_b = 0
        self.skip_a = self.skip_b = 0

    def run(self) -> List[Dict[str, int]]:
        rows: List[Dict[str, int]] = []
        for c, w in enumerate(self.words):
            inp = unpack_word(w)
            rows.append(self.step(c, inp))
        return rows

    def step(self, c: int, q: Dict[str, int]) -> Dict[str, int]:
        rst = q["rst"]
        a_sof, b_sof = q["a_sof"], q["b_sof"]
        a_row, b_row = q["a_row"], q["b_row"]
        a_px, b_px = q["a_pix"], q["b_pix"]

        if rst:
            self.reset()
            return self._row(c, q, post=None, rst_active=True)

        # ---- 组合事件（全部基于沿前状态）----
        tmo_now = self.pend_v and self.pend_age == (ALARM_DELAY - 1)
        dual_sof = a_sof == 1 and b_sof == 1
        late_b_match = (self.pend_v and self.pend_ch == 0 and not tmo_now and
                        b_sof == 1 and b_row == self.pend_row)
        late_a_match = (self.pend_v and self.pend_ch == 1 and not tmo_now and
                        a_sof == 1 and a_row == self.pend_row)
        launch_now = dual_sof or late_a_match or late_b_match
        if dual_sof:
            launch_row = a_row
        elif late_b_match:
            launch_row = b_row
        else:
            launch_row = a_row

        new_pend_a = a_sof == 1 and b_sof == 0 and not late_a_match
        new_pend_b = b_sof == 1 and a_sof == 0 and not late_b_match

        alarm_now = tmo_now
        flush_a = alarm_now and self.pend_ch == 0
        flush_b = alarm_now and self.pend_ch == 1

        kick = self.start_cnt == 1
        pop_en = kick or self.eng_v == 1

        # ---- 主控：pending / 告警输出 ----
        self.alarm_valid = 0
        self.pair_valid = 0
        if alarm_now:
            self.alarm_valid = 1
            self.alarm_row = self.pend_row
            self.alarm_miss = MISS_B if self.pend_ch == 0 else MISS_A
            self.pend_v = 0
            # pend_row/ch/age 保持（RTL 未在该分支赋值）
        elif launch_now:
            self.pend_v = 0
        elif new_pend_a:
            self.pend_v = 1
            self.pend_ch = 0
            self.pend_row = a_row
            self.pend_age = 0
        elif new_pend_b:
            self.pend_v = 1
            self.pend_ch = 1
            self.pend_row = b_row
            self.pend_age = 0
        elif self.pend_v:
            self.pend_age = (self.pend_age + 1) & 0xF

        # ---- 启动倒计时 ----
        if launch_now:
            self.start_cnt = OUT_DELAY
            self.eng_row = launch_row
        elif self.start_cnt != 0:
            self.start_cnt -= 1

        # ---- 配对输出引擎（读沿前 FIFO 队头；行号用稳定的 run_row）----
        if kick:
            self.pair_valid = 1
            self.run_row = self.eng_row
            self.pair_row = self.run_row
            self.pair_col = 0
            self.pair_a = self.mem_a[self.rd_a]
            self.pair_b = self.mem_b[self.rd_b]
            self.eng_v = 1
            self.eng_col = 1
        elif self.eng_v:
            self.pair_valid = 1
            self.pair_row = self.run_row
            self.pair_col = self.eng_col
            self.pair_a = self.mem_a[self.rd_a]
            self.pair_b = self.mem_b[self.rd_b]
            if self.eng_col == ROW_LEN - 1:
                self.eng_v = 0
                self.eng_col = 0
            else:
                self.eng_col += 1

        # ---- 通道 A 接收 + FIFO ----
        self._rx_channel(
            ch="A", sof=a_sof, row=a_row, px=a_px, flush=flush_a, pop=pop_en)
        # ---- 通道 B ----
        self._rx_channel(
            ch="B", sof=b_sof, row=b_row, px=b_px, flush=flush_b, pop=pop_en)

        return self._row(c, q)

    def _rx_channel(self, ch: str, sof: int, row: int, px: int,
                    flush: bool, pop: bool) -> None:
        if ch == "A":
            mem, wr, rd = self.mem_a, self.wr_a, self.rd_a
            rx, cnt, skip = self.rx_a, self.cnt_a, self.skip_a
        else:
            mem, wr, rd = self.mem_b, self.wr_b, self.rd_b
            rx, cnt, skip = self.rx_b, self.cnt_b, self.skip_b

        n_skip = skip
        if flush:
            n_wr = 0
            n_rd = 0
            n_skip = 1
        else:
            n_rd = _wrap_ptr(rd) if pop else rd
            push = ((sof or rx) and (sof or not skip))
            if push:
                mem[wr] = px & 0xFF
                n_wr = _wrap_ptr(wr)
            else:
                n_wr = wr

        # 行接收计数（行首分支最后赋值，与 RTL 源码顺序一致）
        if sof:
            n_rx = 1
            n_cnt = 1
            n_skip = 0
        elif rx:
            if cnt == ROW_LEN - 1:
                n_rx = 0
                n_cnt = 0
            else:
                n_rx = 1
                n_cnt = cnt + 1
        else:
            n_rx = rx
            n_cnt = cnt

        if ch == "A":
            self.wr_a, self.rd_a = n_wr, n_rd
            self.rx_a, self.cnt_a, self.skip_a = n_rx, n_cnt, n_skip
        else:
            self.wr_b, self.rd_b = n_wr, n_rd
            self.rx_b, self.cnt_b, self.skip_b = n_rx, n_cnt, n_skip

    def _row(self, c: int, q: Dict[str, int], post=None,
             rst_active: bool = False) -> Dict[str, int]:
        if rst_active:
            return {
                "cycle": c, "rst": 1,
                "a_sof": q["a_sof"], "a_row": q["a_row"], "a_pix": q["a_pix"],
                "b_sof": q["b_sof"], "b_row": q["b_row"], "b_pix": q["b_pix"],
                "pair_valid": 0, "pair_row": 0, "pair_col": 0,
                "pair_a": 0, "pair_b": 0,
                "alarm_valid": 0, "alarm_row": 0, "alarm_miss": 0,
                "pend_v": 0, "pend_row": 0, "pend_ch": 0, "pend_age": 0,
                "start_cnt": 0, "eng_v": 0, "eng_col": 0,
                "wr_a": 0, "rd_a": 0, "wr_b": 0, "rd_b": 0,
                "rx_a": 0, "cnt_a": 0, "skip_a": 0,
                "rx_b": 0, "cnt_b": 0, "skip_b": 0,
            }
        return {
            "cycle": c, "rst": q["rst"],
            "a_sof": q["a_sof"], "a_row": q["a_row"], "a_pix": q["a_pix"],
            "b_sof": q["b_sof"], "b_row": q["b_row"], "b_pix": q["b_pix"],
            "pair_valid": self.pair_valid, "pair_row": self.pair_row,
            "pair_col": self.pair_col, "pair_a": self.pair_a, "pair_b": self.pair_b,
            "alarm_valid": self.alarm_valid, "alarm_row": self.alarm_row,
            "alarm_miss": self.alarm_miss,
            "pend_v": self.pend_v, "pend_row": self.pend_row,
            "pend_ch": self.pend_ch, "pend_age": self.pend_age,
            "start_cnt": self.start_cnt, "eng_v": self.eng_v,
            "eng_col": self.eng_col,
            "wr_a": self.wr_a, "rd_a": self.rd_a,
            "wr_b": self.wr_b, "rd_b": self.rd_b,
            "rx_a": self.rx_a, "cnt_a": self.cnt_a, "skip_a": self.skip_a,
            "rx_b": self.rx_b, "cnt_b": self.cnt_b, "skip_b": self.skip_b,
        }


def extract_events(ref_rows: List[Dict[str, int]]) -> Dict[str, Any]:
    """从参考 trace 提取像素对分组与告警事件，供网页表格/核对使用。"""
    groups: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    alarms: List[Dict[str, int]] = []
    for r in ref_rows:
        if r["pair_valid"] == 1:
            if cur is None or r["pair_row"] != cur["row"] or \
                    r["pair_col"] != cur["count"]:
                # 新组（正常情况下列连续；复位打断后可能出现残组）
                if cur is not None:
                    groups.append(cur)
                cur = {"row": r["pair_row"], "start_cycle": r["cycle"],
                       "end_cycle": r["cycle"], "count": 1,
                       "first_a": r["pair_a"], "first_b": r["pair_b"]}
            else:
                cur["end_cycle"] = r["cycle"]
                cur["count"] += 1
        else:
            if cur is not None:
                groups.append(cur)
                cur = None
        if r["alarm_valid"] == 1:
            alarms.append({"cycle": r["cycle"], "row": r["alarm_row"],
                           "miss": r["alarm_miss"]})
    if cur is not None:
        groups.append(cur)
    return {"groups": groups, "alarms": alarms}


def pair_sample_meta() -> List[Dict[str, Any]]:
    out = []
    for name in WEB_PAIR_SAMPLES:
        sc = get_pair_scenario(name)
        ref = PairReference(sc.words).run()
        ev = extract_events(ref)
        out.append({
            "name": sc.name,
            "title": sc.title,
            "description": sc.description,
            "cycles": sc.cycles,
            "pair_groups": len(ev["groups"]),
            "pair_beats": sum(g["count"] for g in ev["groups"]),
            "alarms": len(ev["alarms"]),
            "features": sc.features,
            "events": ev,
        })
    return out


if __name__ == "__main__":
    import json
    for nm in PAIR_SCENARIO_BUILDERS:
        sc = get_pair_scenario(nm)
        ref = PairReference(sc.words).run()
        ev = extract_events(ref)
        print(f"== {nm}: cycles={sc.cycles} placements={len(sc.placements)} "
              f"groups={len(ev['groups'])} beats={sum(g['count'] for g in ev['groups'])} "
              f"alarms={len(ev['alarms'])} resets={sc.reset_segments}")
        for g in ev["groups"]:
            print("   pair", g)
        for a in ev["alarms"]:
            print("   alarm", a)
