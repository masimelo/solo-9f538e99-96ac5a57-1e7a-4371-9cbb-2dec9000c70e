//==============================================================================
// row_pair.v
//
// 双波段线阵相机 —— 同位置两路灰度配对模块（单时钟，同步复位，Verilog-2001）。
//
// 背景：质检需比对同一钢条位置两个波段（通道 A / B）的 8 位灰度；原测光模块
//       metering.v 只接一路。本模块在不改动 metering.v 端口与回报时序的前提下，
//       新增两路配对与缺行告警。
//
// 协议（与 sim/pair_vectors.py 黄金模型、sim/tb_pair.v trace 行号严格对齐）：
//   - 两路共用像素时钟 clk；每路每拍一个 8 位像素，每行固定 256 个；
//     行首标记 x_sof 与该行首像素同拍有效，x_row[15:0] 为编码器行号（同物理行
//     两路行号相同）。
//   - 同一物理行至少一路到达；两路都到时，两个行首最多相差 SKEW_MAX=8 拍。
//   - 相邻两行“最早到达的行首”至少相隔 256 拍；每路自身相邻行首也至少相隔
//     256 拍（一行 256 像素）。
//
// 时序（cycle c = 第 c 个上升沿采样到的向量下标，与 trace.csv 行号一致）：
//   - 设较晚行首所在拍为 L = max(sA, sB)。配对流最迟（且本设计固定）在
//     L+2 拍开始输出第 0 列像素对；之后每拍一对，pair_col = 0..255，
//     共 256 对，末对在 L+257 拍。pair_valid 为这 256 拍连续高电平。
//   - 仅一路到达的行不出像素对：以先到行首拍 E 为基准，在 E+9 拍（= 最大
//     允许错位 E+8 的下一拍，确认另一路不会再来）产生单拍 alarm_valid 脉冲，
//     载荷 alarm_row=编码器行号、alarm_miss 为 one-hot：
//       2'b01 = 通道 A 缺失（本行只有 B 到达）
//       2'b10 = 通道 B 缺失（本行只有 A 到达）
//     下一行照常配对。
//   - 同步复位 rst 高有效：清空两个对齐 FIFO、接收计数、pending 行与配对
//     引擎；所有未发出的像素对与告警全部作废；复位释放后必须等新的 x_sof
//     才重新开始。
//
// 像素暂存预算（合计恰好 20 字节）：
//   - 两路各一个深度 FIFO_DEPTH=10、位宽 8 的对齐 FIFO：fifo_a[0:9]、
//     fifo_b[0:9]，2 × 10 × 8 bit = 160 bit = 20 字节。
//   - 为什么深度 10：输出固定在“较晚行首 +2”，早到通道相对晚到通道最多
//     超前 8 拍，其像素在 FIFO 中的驻留深度最大为 8+2=10；晚到通道最深
//     仅 2。FIFO 按严格队列顺序存取，行尾与下一行行首在时间上重叠时也
//     不会错位（队列不会覆盖未读数据）。缺行在告警当拍清空本路 FIFO 并
//     丢弃该行剩余像素，因此缺行的 256 个像素不会进入暂存。
//   - 输入侧永不反压（无 ready/stall）：每拍像素都被接收，FIFO 深度由
//     上述时序界保证不溢出。
//
// 综合友好性：所有时序逻辑仅在 posedge clk 下赋值；存储器为带同步写、
// 异步读的寄存器阵列（Yosys 映射为触发器），所有 reg 在复位/时钟分支中
// 均有确定赋值，综合后无锁存器。
//==============================================================================
`timescale 1ns/1ps

module row_pair #(
    parameter integer ROW_PIXELS = 256,   // 每行像素数
    parameter integer SKEW_MAX   = 8,     // 同行两路行首最大错位（拍）
    parameter integer OUT_DELAY  = 2,     // 较晚行首后第几拍开始输出（固定=2）
    parameter integer ALARM_DELAY = 9,    // 先到行首后第几拍报缺行（=SKEW_MAX+1）
    parameter integer FIFO_DEPTH = SKEW_MAX + OUT_DELAY  // 10 字节/路
) (
    input  wire        clk,
    input  wire        rst,             // 同步复位，高有效

    // 通道 A（波段 1）
    input  wire        a_sof,           // A 行首，与 a_pixel 首像素同拍
    input  wire [15:0] a_row,          // A 编码器行号（a_sof 当拍有效）
    input  wire [7:0]  a_pixel,         // A 每拍一个 8 位像素

    // 通道 B（波段 2）
    input  wire        b_sof,
    input  wire [15:0] b_row,
    input  wire [7:0]  b_pixel,

    // 像素对输出流：每行 256 拍，按列递增
    output reg         pair_valid,      // 配对流有效（256 拍连续高）
    output reg  [15:0] pair_row,        // 本行编码器行号
    output reg  [8:0]  pair_col,        // 列号 0..255
    output reg  [7:0]  pair_a,          // 该列 A 路灰度
    output reg  [7:0]  pair_b,          // 该列 B 路灰度

    // 缺通道告警（单拍脉冲）
    output reg         alarm_valid,     // 缺行告警脉冲
    output reg  [15:0] alarm_row,       // 缺行编码器行号
    output reg  [1:0]  alarm_miss       // one-hot：bit0=A 缺，bit1=B 缺
);

    //--------------------------------------------------------------------------
    // 像素对齐 FIFO：每路 10 字节，合计 20 字节（唯一的像素暂存）
    //--------------------------------------------------------------------------
    reg [7:0] fifo_a [0:FIFO_DEPTH-1];
    reg [7:0] fifo_b [0:FIFO_DEPTH-1];

    reg [3:0] wr_a, rd_a;   // 写/读指针（在 0..FIFO_DEPTH-1 间回绕）
    reg [3:0] wr_b, rd_b;

    //--------------------------------------------------------------------------
    // 每路接收状态：行进行中标志 + 本行已收像素数（首像素拍后 cnt=1）
    // 以及“本行已判定缺路、剩余像素丢弃”标志
    //--------------------------------------------------------------------------
    reg        rx_a;
    reg [8:0]  cnt_a;
    reg        skip_a;
    reg        rx_b;
    reg [8:0]  cnt_b;
    reg        skip_b;

    //--------------------------------------------------------------------------
    // 早到行 pending 记录：等待另一路行首；age 为距先到行首的拍数
    //   pend_ch = 1'b0 : 先到/唯一到达的是 A
    //   pend_ch = 1'b1 : 先到/唯一到达的是 B
    //--------------------------------------------------------------------------
    reg         pend_v;
    reg [15:0]  pend_row;
    reg         pend_ch;
    reg [3:0]   pend_age;

    //--------------------------------------------------------------------------
    // 配对引擎：launch 后用 start_cnt 倒计时 OUT_DELAY 拍，kick 当拍输出
    // 第 0 对；eng_v/eng_col 驱动随后 256 对。
    //--------------------------------------------------------------------------
    reg [1:0]   start_cnt;
    reg [15:0]  eng_row;     // launch 当拍锁存的“下一个作业”行号（kick 时装入 run_row）
    reg [15:0]  run_row;      // 当前正在输出的流的行号（kick 时锁存，全程稳定；
                              // 即使下一行 launch 恰在本流末尾 1~2 拍内到达也不被改写）
    reg         eng_v;
    reg [8:0]   eng_col;

    //--------------------------------------------------------------------------
    // 组合事件
    //--------------------------------------------------------------------------
    // pending 行到达 E+9（pend_age 在 E+9 当拍为 ALARM_DELAY-1=8）
    wire tmo_now = pend_v && (pend_age == (ALARM_DELAY - 1));

    // 两路行首同拍（错位 0）
    wire dual_sof = a_sof && b_sof;

    // A 先到 pending、B 在 1..8 拍后到达（行号一致）-> 较晚行首在 B
    wire late_b_match = pend_v && (pend_ch == 1'b0) && !tmo_now &&
                        b_sof && (b_row == pend_row);
    // B 先到 pending、A 随后到达 -> 较晚行首在 A
    wire late_a_match = pend_v && (pend_ch == 1'b1) && !tmo_now &&
                        a_sof && (a_row == pend_row);

    // 本行配对启动事件，L = 较晚行首所在拍
    wire launch_now = dual_sof || late_a_match || late_b_match;
    wire [15:0] launch_row =
        dual_sof        ? a_row :
        late_b_match     ? b_row : a_row;   // late_a_match 时用 a_row

    // 新的“先到/独行”行首（不属于对已有 pending 的配对）
    wire new_pend_a = a_sof && !b_sof && !late_a_match;
    wire new_pend_b = b_sof && !a_sof && !late_b_match;

    // 缺行告警当拍：清空“实际到达那一路”的 FIFO 并丢弃其本行剩余像素
    wire alarm_now = tmo_now;
    wire flush_a   = alarm_now && (pend_ch == 1'b0); // 只有 A 到 -> 清 A
    wire flush_b   = alarm_now && (pend_ch == 1'b1); // 只有 B 到 -> 清 B

    // 配对输出拍：kick（第 0 对）或引擎运行中的后续列；同时弹出两个 FIFO 队头
    wire kick   = (start_cnt == 2'd1);   // launch 后第 OUT_DELAY 拍
    wire pop_en = kick || eng_v;

    integer i;

    //--------------------------------------------------------------------------
    // 接收 + 对齐 FIFO 时序（A/B 两路；与控制器块分开，避免同一 reg 多驱动）
    //--------------------------------------------------------------------------
    always @(posedge clk) begin
        if (rst) begin
            for (i = 0; i < FIFO_DEPTH; i = i + 1) begin
                fifo_a[i] <= 8'd0;
                fifo_b[i] <= 8'd0;
            end
            wr_a <= 4'd0; rd_a <= 4'd0;
            wr_b <= 4'd0; rd_b <= 4'd0;

            rx_a  <= 1'b0; cnt_a <= 9'd0; skip_a <= 1'b0;
            rx_b  <= 1'b0; cnt_b <= 9'd0; skip_b <= 1'b0;
        end else begin
            //--------------------------------------------------------------
            // 通道 A：FIFO 指针 / 写入 / 弹出 / 告警清空
            //--------------------------------------------------------------
            if (flush_a) begin
                // 缺行告警：丢弃本行已暂存的前缀，队列归零
                wr_a <= 4'd0;
                rd_a <= 4'd0;
            end else begin
                if (pop_en)
                    rd_a <= (rd_a == FIFO_DEPTH - 1) ? 4'd0 : rd_a + 4'd1;
                // 行首拍无条件写入新行首像素；行内仅在未被判缺丢弃时写入
                if ((a_sof || rx_a) && (a_sof || !skip_a)) begin
                    fifo_a[wr_a] <= a_pixel;
                    wr_a <= (wr_a == FIFO_DEPTH - 1) ? 4'd0 : wr_a + 4'd1;
                end
            end
            if (flush_a)
                skip_a <= 1'b1;          // 本行余下像素不再入队

            // A 行接收计数（行首拍计为第 1 个像素）
            if (a_sof) begin
                rx_a  <= 1'b1;
                cnt_a <= 9'd1;
                skip_a <= 1'b0;          // 新行恢复接收
            end else if (rx_a) begin
                if (cnt_a == ROW_PIXELS - 1) begin   // 当前为第 256 个
                    rx_a  <= 1'b0;
                    cnt_a <= 9'd0;
                end else begin
                    cnt_a <= cnt_a + 9'd1;
                end
            end

            //--------------------------------------------------------------
            // 通道 B
            //--------------------------------------------------------------
            if (flush_b) begin
                wr_b <= 4'd0;
                rd_b <= 4'd0;
            end else begin
                if (pop_en)
                    rd_b <= (rd_b == FIFO_DEPTH - 1) ? 4'd0 : rd_b + 4'd1;
                if ((b_sof || rx_b) && (b_sof || !skip_b)) begin
                    fifo_b[wr_b] <= b_pixel;
                    wr_b <= (wr_b == FIFO_DEPTH - 1) ? 4'd0 : wr_b + 4'd1;
                end
            end
            if (flush_b)
                skip_b <= 1'b1;

            if (b_sof) begin
                rx_b  <= 1'b1;
                cnt_b <= 9'd1;
                skip_b <= 1'b0;
            end else if (rx_b) begin
                if (cnt_b == ROW_PIXELS - 1) begin
                    rx_b  <= 1'b0;
                    cnt_b <= 9'd0;
                end else begin
                    cnt_b <= cnt_b + 9'd1;
                end
            end
        end
    end

    //--------------------------------------------------------------------------
    // 主控：pending/超时告警 + 启动倒计时 + 配对输出引擎
    //--------------------------------------------------------------------------
    always @(posedge clk) begin
        if (rst) begin
            pend_v     <= 1'b0;
            pend_row   <= 16'd0;
            pend_ch    <= 1'b0;
            pend_age   <= 4'd0;

            start_cnt  <= 2'd0;
            eng_row    <= 16'd0;
            run_row    <= 16'd0;
            eng_v      <= 1'b0;
            eng_col    <= 9'd0;

            pair_valid <= 1'b0;
            pair_row   <= 16'd0;
            pair_col   <= 9'd0;
            pair_a     <= 8'd0;
            pair_b     <= 8'd0;

            alarm_valid<= 1'b0;
            alarm_row  <= 16'd0;
            alarm_miss <= 2'b00;
        end else begin
            // 输出脉冲默认单拍/流内由引擎显式置位
            pair_valid  <= 1'b0;
            alarm_valid <= 1'b0;

            //--------------------------------------------------------------
            // pending 行跟踪与缺行告警（优先级：告警 > 配对 > 新 pending > 老化）
            //--------------------------------------------------------------
            if (alarm_now) begin
                // E+9：另一路在 E+1..E+8 内始终未到，判定缺路
                alarm_valid <= 1'b1;
                alarm_row   <= pend_row;
                // pend_ch=0 表示只有 A 到 -> 缺 B(bit1)；反之缺 A(bit0)
                alarm_miss  <= (pend_ch == 1'b0) ? 2'b10 : 2'b01;
                pend_v      <= 1'b0;
            end else if (launch_now) begin
                // 两路齐了（同拍或晚到匹配）：该 pending 转为配对作业
                pend_v <= 1'b0;
            end else if (new_pend_a) begin
                pend_v   <= 1'b1;
                pend_ch  <= 1'b0;
                pend_row <= a_row;
                pend_age <= 4'd0;
            end else if (new_pend_b) begin
                pend_v   <= 1'b1;
                pend_ch  <= 1'b1;
                pend_row <= b_row;
                pend_age <= 4'd0;
            end else if (pend_v) begin
                pend_age <= pend_age + 4'd1;
            end

            //--------------------------------------------------------------
            // 启动倒计时：launch 当拍装入 OUT_DELAY(=2)；
            //   L   拍：start_cnt<=2
            //   L+1 拍：cnt 2->1
            //   L+2 拍：cnt==1 => kick，输出第 0 对（恰为“较晚行首后第 2 拍”）
            //--------------------------------------------------------------
            if (launch_now) begin
                start_cnt <= OUT_DELAY[1:0];
                eng_row   <= launch_row;
            end else if (start_cnt != 2'd0) begin
                start_cnt <= start_cnt - 2'd1;
            end

            //--------------------------------------------------------------
            // 配对输出引擎：kick 输出 col0，随后 eng_v 逐列输出 256 对
            // 队头数据为 FIFO 异步读（mem[rd]），在本沿被输出寄存器采样，
            // 与 FIFO 块的指针/写入更新同为沿后生效，读到的是本沿之前的队头。
            //--------------------------------------------------------------
            if (kick) begin
                pair_valid <= 1'b1;
                pair_row   <= eng_row;
                run_row    <= eng_row;       // 本流行号在整个 256 拍流内保持
                pair_col   <= 9'd0;
                pair_a     <= fifo_a[rd_a];
                pair_b     <= fifo_b[rd_b];
                eng_v      <= 1'b1;
                eng_col    <= 9'd1;
            end else if (eng_v) begin
                pair_valid <= 1'b1;
                pair_row   <= run_row;
                pair_col   <= eng_col;
                pair_a     <= fifo_a[rd_a];
                pair_b     <= fifo_b[rd_b];
                if (eng_col == ROW_PIXELS - 1) begin
                    eng_v   <= 1'b0;
                    eng_col <= 9'd0;
                end else begin
                    eng_col <= eng_col + 9'd1;
                end
            end
        end
    end

endmodule
