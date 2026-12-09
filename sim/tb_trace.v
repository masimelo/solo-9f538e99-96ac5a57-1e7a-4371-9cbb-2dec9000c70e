//==============================================================================
// tb_trace.v — 通用逐拍跟踪测试台（Icarus Verilog）
//
// 运行目录中需要：
//   inputs.hex ：每行一个 10bit 字 {rst, sof, pixel[7:0]}（十六进制）
//   cycles.txt ：一个整数，表示总拍数 N
// 产出：
//   trace.csv  ：每个上升沿一行（cycle 与输入向量下标严格对齐），
//                包含输入、DUT 内部状态与回报端口，供 Python 黄金模型核对；
//   wave.vcd   ：DUT 波形，可用 GTKWave 打开，也供交付前波形对照。
//
// 对齐约定：
//   t=0 立即驱动第 0 个向量；时钟半周期 5ns，首个上升沿在 t=5 采样向量 0；
//   第 c>=1 个向量在第 c 个 negedge（t=10c）驱动，早于第 c 个上升沿
//   （t=5+10c）。记录块在每个上升沿后 #1 采样，cycle 即上升沿序号。
//==============================================================================
`timescale 1ns/1ps

module tb_trace;

    reg         clk = 1'b0;
    reg         rst = 1'b0;
    reg         sof = 1'b0;
    reg [7:0]   pixel = 8'd0;

    wire        report_valid;
    wire [15:0] report_row;
    wire [4:0]  report_bin128;
    wire [4:0]  report_bin244;

    metering dut (
        .clk           (clk),
        .rst           (rst),
        .pixel         (pixel),
        .sof           (sof),
        .report_valid  (report_valid),
        .report_row    (report_row),
        .report_bin128 (report_bin128),
        .report_bin244 (report_bin244)
    );

    always #5 clk = ~clk;

    initial begin
        $dumpfile("wave.vcd");
        $dumpvars(0, dut);
    end

    localparam integer MAX_CYCLES = 8192;
    reg [9:0] in_mem [0:MAX_CYCLES - 1];

    integer cycles;
    integer c;
    integer fd;
    integer tfd;
    integer rec_c;
    integer rc;

    // 驱动向量
    initial begin
        cycles = 0;
        fd = $fopen("cycles.txt", "r");
        if (fd == 0) begin
            $display("TB_ERROR: cannot open cycles.txt");
            $finish;
        end
        rc = $fscanf(fd, "%d", cycles);
        $fclose(fd);
        if (cycles < 1 || cycles > MAX_CYCLES) begin
            $display("TB_ERROR: bad cycles=%0d", cycles);
            $finish;
        end

        $readmemh("inputs.hex", in_mem);

        tfd = $fopen("trace.csv", "w");
        $fwrite(tfd,
            "cycle,rst,sof,pixel,bin,rx_active,pix_cnt,acc_sel,row_id,job_row,q_act,q_tick,report_valid,report_row,report_bin128,report_bin244\n");

        // 第 0 拍在 t=0 驱动，保证首个上升沿即可采样
        {rst, sof, pixel} = in_mem[0];

        for (c = 1; c < cycles; c = c + 1) begin
            @(negedge clk);
            {rst, sof, pixel} = in_mem[c];
        end

        // 等记录块写完最后一行
        wait (rec_c >= cycles);
        #30;
        $fclose(tfd);
        $display("TB_TRACE_DONE cycles=%0d", cycles);
        $finish;
    end

    // 逐拍记录（每个上升沿后 #1，NBA 已稳定）
    initial begin
        rec_c = 0;
        while (rec_c < cycles) begin
            @(posedge clk);
            #1;
            $fwrite(tfd,
                "%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d\n",
                rec_c, rst, sof, pixel, dut.bin,
                dut.rx_active, dut.pix_cnt, dut.acc_sel, dut.row_id, dut.job_row,
                dut.q_act, dut.q_tick,
                report_valid, report_row, report_bin128, report_bin244);
            rec_c = rec_c + 1;
        end
    end

    // 看门狗
    initial begin
        #2_000_000;
        $display("TB_TIMEOUT cycles=%0d rec=%0d", cycles, rec_c);
        $finish;
    end

endmodule
