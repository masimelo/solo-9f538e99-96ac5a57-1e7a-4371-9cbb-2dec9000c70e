//==============================================================================
// metering.v
//
// 线阵相机补光控制用测光模块（单时钟，同步复位，可综合 Verilog-2001）。
//
// 功能：
//   - 每拍接收一个 8 位像素 pixel；行首标记 sof 与该行首像素同拍有效。
//   - 每行固定 256 个像素；相邻两行之间允许 0 空拍（背靠背）。
//   - 亮度档 = 像素高 5 位 pixel[7:3]，共 32 档（0..31，从暗到亮）。
//   - 收齐一行后，在 8 拍内给出本行“从暗到亮第 128 / 第 244 个像素”
//     所在的亮度档 report_bin128 / report_bin244，并回报 1 次行号 report_row。
//   - report_valid 为单拍脉冲；本设计固定在“末像素所在拍之后第 6 拍”拉高，
//     载荷在该拍稳定（延迟 6 <= 8，留 2 拍余量）。
//   - 两行使用两片 32x9 直方图乒乓：行 N 的分位计算与行 N+1 的采集并行，
//     回报期间照常接收下一行。
//   - 同步复位 rst 有效时：清空两片直方图、回报流水线与行号；所有尚未回报
//     的行全部作废；复位释放后必须等下一个 sof 才重新开始接收。
//
// 时序约定（与 sim/tb_trace.v 的 trace.csv 行号一致）：
//   第 k 个上升沿采样到的输入对应第 k 个向量；末像素位于第 e 拍，
//   report_valid 在第 e+6 拍为 1。
//
// 综合友好性：分位搜索拆成“树和寄存器拍 + 5 级二分搜索拍”，每个组合段
// 都很短；所有时序逻辑均在 posedge clk 下赋值，无锁存器。
//==============================================================================
`timescale 1ns/1ps

module metering #(
    parameter integer ROW_PIXELS = 256
) (
    input  wire        clk,
    input  wire        rst,          // 同步复位，高有效
    input  wire [7:0]  pixel,        // 8 位像素，每拍一个
    input  wire        sof,          // 行首标记，随首像素同拍送入
    output reg         report_valid, // 每行一个单拍回报脉冲
    output reg  [15:0] report_row,   // 行号（复位域内从 1 开始）
    output reg  [4:0]  report_bin128,// 第 128 暗像素所在档 (pixel[7:3])
    output reg  [4:0]  report_bin244 // 第 244 暗像素所在档 (pixel[7:3])
);

    // 固定协议常量
    localparam [8:0] RANK_DARK  = 9'd128;
    localparam [8:0] RANK_BRIGHT= 9'd244;
    localparam [8:0] LAST_CNT   = ROW_PIXELS - 1; // 255：当前拍为第 256 个像素

    //--------------------------------------------------------------------------
    // 乒乓直方图：每片 32 档，计数 0..256，9 位足够
    //--------------------------------------------------------------------------
    reg [8:0] hist0 [0:31];
    reg [8:0] hist1 [0:31];

    //--------------------------------------------------------------------------
    // 组合分层求和树（对齐块），把 32 个计数折成 2/4/8/16 像素块的和。
    // 深度仅 4 级加法，供二分搜索每一步直接选左半块。
    //--------------------------------------------------------------------------
    wire [8:0] tree2_0  [0:15];  // 块大小 2
    wire [8:0] tree4_0  [0:7];   // 块大小 4
    wire [8:0] tree8_0  [0:3];   // 块大小 8
    wire [8:0] tree16_0 [0:1];   // 块大小 16
    wire [8:0] tree2_1  [0:15];
    wire [8:0] tree4_1  [0:7];
    wire [8:0] tree8_1  [0:3];
    wire [8:0] tree16_1 [0:1];

    genvar g;
    generate
        for (g = 0; g < 16; g = g + 1) begin : gen_tree2
            assign tree2_0[g]  = hist0[2*g]     + hist0[2*g + 1];
            assign tree2_1[g]  = hist1[2*g]     + hist1[2*g + 1];
        end
        for (g = 0; g < 8; g = g + 1) begin : gen_tree4
            assign tree4_0[g]  = tree2_0[2*g]   + tree2_0[2*g + 1];
            assign tree4_1[g]  = tree2_1[2*g]   + tree2_1[2*g + 1];
        end
        for (g = 0; g < 4; g = g + 1) begin : gen_tree8
            assign tree8_0[g]  = tree4_0[2*g]   + tree4_0[2*g + 1];
            assign tree8_1[g]  = tree4_1[2*g]   + tree4_1[2*g + 1];
        end
        for (g = 0; g < 2; g = g + 1) begin : gen_tree16
            assign tree16_0[g] = tree8_0[2*g]   + tree8_0[2*g + 1];
            assign tree16_1[g] = tree8_1[2*g]   + tree8_1[2*g + 1];
        end
    endgenerate

    // 树和的注册拍结果（只锁存本次作业所用 bank），切断 hist->搜索 的长路径
    reg [8:0] qt2  [0:15];
    reg [8:0] qt4  [0:7];
    reg [8:0] qt8  [0:3];
    reg [8:0] qt16 [0:1];

    //--------------------------------------------------------------------------
    // 接收侧状态
    //--------------------------------------------------------------------------
    reg         rx_active;   // 1 = 正在接收一行（已收到首像素）
    reg [8:0]   pix_cnt;     // 当前拍之前本行已收像素数（首像素拍后为 1）
    reg         acc_sel;     // 当前行写入的直方图 bank：0=hist0, 1=hist1
    reg [15:0]  row_id;      // 当前行号（复位域内 1 起）
    reg [15:0]  job_row;     // 行结束时锁存的行号，供 6 拍后回报

    wire [4:0]  bin = pixel[7:3];

    //--------------------------------------------------------------------------
    // 分位搜索流水线状态
    //   q_tick=0 : 锁存分层求和树
    //   q_tick=1..4 : 二分第 0..3 步（半块 16/8/4/2），更新 base/rem
    //   q_tick=5 : 二分第 4 步（半块 1，直接取 hist 叶节点）并产生回报
    //   q_tick=7 : 空闲
    //--------------------------------------------------------------------------
    reg         q_act;
    reg [2:0]   q_tick;
    reg         q_bank;
    reg [4:0]   b128, b244;   // 当前候选块起始档
    reg [8:0]   r128, r244;   // 当前块内剩余名次

    // 选择某一搜索步的左半块求和
    function [8:0] f_left_sum;
        input [2:0] tick;
        input [4:0] base;
        input       bank;
        begin
            case (tick)
                3'd1: f_left_sum = qt16[base[4]];          // 块16，索引 base>>4
                3'd2: f_left_sum = qt8[base[4:3]];         // 块8
                3'd3: f_left_sum = qt4[base[4:2]];         // 块4
                3'd4: f_left_sum = qt2[base[4:1]];         // 块2
                3'd5: begin                                  // 块1：直方图叶
                    if (bank == 1'b0) f_left_sum = hist0[base];
                    else              f_left_sum = hist1[base];
                end
                default: f_left_sum = 9'd0;
            endcase
        end
    endfunction

    // 一步二分：名次 <= 左半和则留在左半，否则进入右半并扣减名次
    // 返回 {new_base[4:0], new_rem[8:0]}
    function [13:0] f_step;
        input [4:0] base;
        input [8:0] rem;
        input [8:0] left_sum;
        input [4:0] half;
        reg   [4:0] nb;
        reg   [8:0] nr;
        begin
            if (rem <= left_sum) begin
                nb = base;
                nr = rem;
            end else begin
                nb = base + half;
                nr = rem - left_sum;
            end
            f_step = {nb, nr};
        end
    endfunction

    function [4:0] f_half;
        input [2:0] tick;
        begin
            case (tick)
                3'd1: f_half = 5'd16;
                3'd2: f_half = 5'd8;
                3'd3: f_half = 5'd4;
                3'd4: f_half = 5'd2;
                default: f_half = 5'd1;   // tick 5
            endcase
        end
    endfunction

    wire [8:0]  ls128 = f_left_sum(q_tick, b128, q_bank);
    wire [8:0]  ls244 = f_left_sum(q_tick, b244, q_bank);
    wire [4:0]  halfw = f_half(q_tick);
    wire [13:0] st128 = f_step(b128, r128, ls128, halfw);
    wire [13:0] st244 = f_step(b244, r244, ls244, halfw);

    // 当前拍是否接收像素（SOF 拍或行进行中）
    wire        accept = sof || rx_active;

    integer i;

    //--------------------------------------------------------------------------
    // 单一时序 always：复位 / 接收 / 直方图 / 分位流水线 / 回报
    //--------------------------------------------------------------------------
    always @(posedge clk) begin
        if (rst) begin
            // 同步复位：两片直方图全部作废
            for (i = 0; i < 32; i = i + 1) begin
                hist0[i] <= 9'd0;
                hist1[i] <= 9'd0;
            end
            for (i = 0; i < 16; i = i + 1) qt2[i]  <= 9'd0;
            for (i = 0; i < 8;  i = i + 1) qt4[i]  <= 9'd0;
            for (i = 0; i < 4;  i = i + 1) qt8[i]  <= 9'd0;
            for (i = 0; i < 2;  i = i + 1) qt16[i] <= 9'd0;

            rx_active    <= 1'b0;   // 复位后等待下一个 sof
            pix_cnt      <= 9'd0;
            acc_sel      <= 1'b0;
            row_id       <= 16'd0;
            job_row      <= 16'd0;

            q_act        <= 1'b0;
            q_tick       <= 3'd7;
            q_bank       <= 1'b0;
            b128         <= 5'd0;
            b244         <= 5'd0;
            r128         <= RANK_DARK;
            r244         <= RANK_BRIGHT;

            report_valid <= 1'b0;
            report_row   <= 16'd0;
            report_bin128<= 5'd0;
            report_bin244<= 5'd0;
        end else begin
            // 回报脉冲默认单拍拉低；仅在流水线最后一拍置高
            report_valid <= 1'b0;

            //--------------------------------------------------------------
            // 分位搜索流水线
            //--------------------------------------------------------------
            if (q_act) begin
                case (q_tick)
                    3'd0: begin
                        // 锁存作业 bank 的分层树和（此时末像素已计入直方图）
                        for (i = 0; i < 16; i = i + 1)
                            qt2[i] <= q_bank ? tree2_1[i] : tree2_0[i];
                        for (i = 0; i < 8; i = i + 1)
                            qt4[i] <= q_bank ? tree4_1[i] : tree4_0[i];
                        for (i = 0; i < 4; i = i + 1)
                            qt8[i] <= q_bank ? tree8_1[i] : tree8_0[i];
                        for (i = 0; i < 2; i = i + 1)
                            qt16[i] <= q_bank ? tree16_1[i] : tree16_0[i];
                        q_tick <= 3'd1;
                    end

                    3'd1, 3'd2, 3'd3, 3'd4: begin
                        // 第 0..3 步：更新候选块基址与剩余名次
                        b128 <= st128[13:9];
                        r128 <= st128[8:0];
                        b244 <= st244[13:9];
                        r244 <= st244[8:0];
                        q_tick <= q_tick + 3'd1;
                    end

                    3'd5: begin
                        // 第 4 步完成：st 的 new_base 即最终亮度档；产生回报
                        report_bin128 <= st128[13:9];
                        report_bin244 <= st244[13:9];
                        report_row    <= job_row;
                        report_valid  <= 1'b1;   // 末像素后第 6 拍（见注释）

                        // 扫描已结束，清空本作业 bank，供隔一行后复用
                        for (i = 0; i < 32; i = i + 1) begin
                            if (q_bank == 1'b0) hist0[i] <= 9'd0;
                            else                hist1[i] <= 9'd0;
                        end

                        q_act  <= 1'b0;
                        q_tick <= 3'd7;
                    end

                    default: begin
                        q_act  <= 1'b0;
                        q_tick <= 3'd7;
                    end
                endcase
            end

            //--------------------------------------------------------------
            // 直方图写入（当前拍像素属于某行时）
            //--------------------------------------------------------------
            if (accept) begin
                if (acc_sel == 1'b0)
                    hist0[bin] <= hist0[bin] + 9'd1;
                else
                    hist1[bin] <= hist1[bin] + 9'd1;
            end

            //--------------------------------------------------------------
            // 行接收 / 帧边界
            //--------------------------------------------------------------
            if (sof) begin
                // 行首标记与首像素同拍：开始（或背靠背开始）一行。
                // 复位后 rx_active=0，必须等到此 sof 才接收。
                rx_active <= 1'b1;
                pix_cnt   <= 9'd1;
                row_id    <= row_id + 16'd1;
            end else if (rx_active) begin
                // 行内后续像素
                if (pix_cnt == LAST_CNT) begin
                    // 当前拍是第 256 个（末）像素：本行收齐。
                    // 启动分位作业，锁存行号与 bank，并把采集切到另一片 bank。
                    q_act    <= 1'b1;
                    q_tick   <= 3'd0;
                    q_bank   <= acc_sel;
                    job_row  <= row_id;
                    b128     <= 5'd0;
                    b244     <= 5'd0;
                    r128     <= RANK_DARK;
                    r244     <= RANK_BRIGHT;

                    acc_sel    <= ~acc_sel;   // 下一行（可能下一拍就来）用另一片
                    rx_active  <= 1'b0;       // 回到等 sof 状态
                    pix_cnt    <= 9'd0;
                end else begin
                    pix_cnt <= pix_cnt + 9'd1;
                end
            end
            // rx_active==0 且 sof==0：行间隙/复位后等待，像素忽略
        end
    end

endmodule
