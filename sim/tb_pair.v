//==============================================================================
// tb_pair.v — 双波段配对模块逐拍跟踪测试台（Icarus Verilog）
//
// 运行目录中需要：
//   pair_inputs.hex : 每行一个 51bit 打包字（十六进制，13 位）：
//       {rst(1), a_sof(1), b_sof(1),
//        a_row[15:0], b_row[15:0], a_pixel[7:0], b_pixel[7:0]}
//     位布局：bit50 rst / bit49 a_sof / bit48 b_sof /
//             bit47..32 a_row / bit31..16 b_row /
//             bit15..8 a_pixel / bit7..0 b_pixel
//   pair_cycles.txt : 总拍数 N
// 产出：
//   pair_trace.csv : 每个上升沿一行（cycle 与输入向量下标严格对齐），
//                    含两路输入、配对输出、告警与关键内部状态；
//   wave.vcd       : row_pair 波形（GTKWave / 网页 VCD 下载）。
//
// 对齐约定与 sim/tb_trace.v 相同：t=0 驱动第 0 个向量，首个上升沿 t=5
// 采样向量 0；第 c 个向量在第 c 个 negedge（t=10c）驱动；记录块在每个
// 上升沿后 #1 采样，cycle 即上升沿序号。
//==============================================================================
`timescale 1ns/1ps

module tb_pair;

    reg         clk = 1'b0;
    reg         rst = 1'b0;
    reg         a_sof = 1'b0;
    reg         b_sof = 1'b0;
    reg [15:0]  a_row = 16'd0;
    reg [15:0]  b_row = 16'd0;
    reg [7:0]   a_pixel = 8'd0;
    reg [7:0]   b_pixel = 8'd0;

    wire        pair_valid;
    wire [15:0] pair_row;
    wire [8:0]  pair_col;
    wire [7:0]  pair_a;
    wire [7:0]  pair_b;
    wire        alarm_valid;
    wire [15:0] alarm_row;
    wire [1:0]  alarm_miss;

    row_pair dut (
        .clk         (clk),
        .rst         (rst),
        .a_sof       (a_sof),
        .a_row       (a_row),
        .a_pixel     (a_pixel),
        .b_sof       (b_sof),
        .b_row       (b_row),
        .b_pixel     (b_pixel),
        .pair_valid  (pair_valid),
        .pair_row    (pair_row),
        .pair_col    (pair_col),
        .pair_a      (pair_a),
        .pair_b      (pair_b),
        .alarm_valid (alarm_valid),
        .alarm_row   (alarm_row),
        .alarm_miss  (alarm_miss)
    );

    always #5 clk = ~clk;

    initial begin
        $dumpfile("wave.vcd");
        $dumpvars(0, dut);
    end

    localparam integer MAX_CYCLES = 16384;
    reg [50:0] in_mem [0:MAX_CYCLES - 1];

    integer cycles;
    integer c;
    integer fd;
    integer tfd;
    integer rec_c;
    integer rc;

    // 驱动向量
    initial begin
        cycles = 0;
        fd = $fopen("pair_cycles.txt", "r");
        if (fd == 0) begin
            $display("TB_PAIR_ERROR: cannot open pair_cycles.txt");
            $finish;
        end
        rc = $fscanf(fd, "%d", cycles);
        $fclose(fd);
        if (cycles < 1 || cycles > MAX_CYCLES) begin
            $display("TB_PAIR_ERROR: bad cycles=%0d rc=%0d", cycles, rc);
            $finish;
        end

        $readmemh("pair_inputs.hex", in_mem);

        tfd = $fopen("pair_trace.csv", "w");
        $fwrite(tfd, "cycle,rst,a_sof,a_row,a_pix,b_sof,b_row,b_pix,pair_valid,pair_row,pair_col,pair_a,pair_b,alarm_valid,alarm_row,alarm_miss,pend_v,pend_row,pend_ch,pend_age,start_cnt,eng_v,eng_col,wr_a,rd_a,wr_b,rd_b,rx_a,cnt_a,skip_a,rx_b,cnt_b,skip_b\n");

        // 第 0 拍在 t=0 驱动，保证首个上升沿即可采样
        {rst, a_sof, b_sof, a_row, b_row, a_pixel, b_pixel} = in_mem[0];

        for (c = 1; c < cycles; c = c + 1) begin
            @(negedge clk);
            {rst, a_sof, b_sof, a_row, b_row, a_pixel, b_pixel} = in_mem[c];
        end

        wait (rec_c >= cycles);
        #30;
        $fclose(tfd);
        $display("TB_PAIR_DONE cycles=%0d", cycles);
        $finish;
    end

    // 逐拍记录（每个上升沿后 #1，NBA 已稳定）
    initial begin
        rec_c = 0;
        while (rec_c < cycles) begin
            @(posedge clk);
            #1;
            $fwrite(tfd, "%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d\n",
                rec_c, rst, a_sof, a_row, a_pixel, b_sof, b_row, b_pixel,
                pair_valid, pair_row, pair_col, pair_a, pair_b,
                alarm_valid, alarm_row, alarm_miss,
                dut.pend_v, dut.pend_row, dut.pend_ch, dut.pend_age,
                dut.start_cnt, dut.eng_v, dut.eng_col,
                dut.wr_a, dut.rd_a, dut.wr_b, dut.rd_b,
                dut.rx_a, dut.cnt_a, dut.skip_a,
                dut.rx_b, dut.cnt_b, dut.skip_b);
            rec_c = rec_c + 1;
        end
    end

    // 看门狗
    initial begin
        #5_000_000;
        $display("TB_PAIR_TIMEOUT cycles=%0d rec=%0d", cycles, rec_c);
        $finish;
    end

endmodule
