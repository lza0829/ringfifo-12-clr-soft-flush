`timescale 1ns/1ps

// 12-clr-soft-flush 测试台
// 覆盖：软清脉冲后水位归零、空真满假；清后首读脏数（红态）与归零绿态；
//       软清段 vs 硬复位对照段首段占用轨迹成对可对拍；满空不同真/水位不越界；
//       邻档禁串（软清浅环不误伤深环；中环十写不冲归零结论）；节拍可对拍。
module tb_ring_fifo;
    reg clk = 0;
    reg rst_n = 0;
    reg flush = 0;
    reg [1:0] depth_sel = 0;
    reg wr_en = 0;
    reg [7:0] wr_data = 0;
    reg rd_en = 0;
    wire full, almost_full, empty, almost_empty;
    wire [7:0] rd_data;
    wire [5:0] level;

    always #5 clk = ~clk;

    ring_fifo_top dut (
        .clk(clk), .rst_n(rst_n), .flush(flush), .depth_sel(depth_sel),
        .wr_en(wr_en), .wr_data(wr_data), .full(full), .almost_full(almost_full),
        .rd_en(rd_en), .rd_data(rd_data), .empty(empty), .almost_empty(almost_empty),
        .level(level)
    );

    integer cycle;
    integer fail;
    integer i;
    integer seen_level;
    reg [127:0] seg;       // 段标（ASCII）
    reg [31:0]  color;     // 红态/绿态标记
    integer soft_traj [0:8];
    integer hard_traj [0:8];
    integer traj_n;
    integer mark_dirty;    // 软清前最后一笔入队数据，用于脏数核对

    task tick;
        begin
            @(posedge clk);
            #1;
            cycle = cycle + 1;
            // 全程不变量：满空不得同真；水位不得越界
            if (full && empty) begin
                $display("FAIL full&empty both true @%0d", cycle); fail = fail + 1;
            end
            if (level > 32) begin
                $display("FAIL level out of range lvl=%0d @%0d", level, cycle); fail = fail + 1;
            end
            $display("ROW %0d sel=%0d rst=%0d fl=%0d wr=%0d wd=%02h rd=%0d rdv=%02h full=%0d empty=%0d af=%0d ae=%0d lvl=%0d tag=%0s c=%0s",
                cycle, depth_sel, rst_n, flush, wr_en, wr_data, rd_en, rd_data,
                full, empty, almost_full, almost_empty, level, seg, color);
        end
    endtask

    task expect_level(input integer exp);
        begin
            if (level !== exp) begin
                $display("FAIL level got=%0d exp=%0d @%0d", level, exp, cycle);
                fail = fail + 1;
            end
        end
    endtask

    task do_reset;
        begin
            seg = "HRST"; color = "NEU";
            rst_n = 0; tick; rst_n = 1; tick;
        end
    endtask

    task do_flush;
        begin
            seg = "SFLUSH"; color = "GRN";
            flush = 1; tick; flush = 0;
        end
    endtask

    task do_write(input [7:0] d);
        begin
            wr_en = 1; wr_data = d; tick; wr_en = 0;
        end
    endtask

    task do_read;
        begin
            rd_en = 1; tick; rd_en = 0;
        end
    endtask

    initial begin
        cycle = 0; fail = 0; seg = "INIT"; color = "NEU";
        $display("BEGIN ringfifo tb");
        rst_n = 0; flush = 0; wr_en = 0; rd_en = 0; wr_data = 0; depth_sel = 0;
        repeat (3) tick;
        rst_n = 1;
        tick;

        // ===== 基线演阵（浅环 depth8），保 A01-A12 =====
        // 演阵：空读不得下水
        seg = "EMPTYRD"; color = "NEU";
        rd_en = 1; tick; rd_en = 0; expect_level(0);
        if (!empty) begin $display("FAIL empty"); fail = fail + 1; end

        // 入队 5 笔
        seg = "W5"; color = "NEU";
        for (i = 0; i < 5; i = i + 1) begin
            wr_en = 1; wr_data = 8'h10 + i; tick;
        end
        wr_en = 0; tick; expect_level(5);

        // 出队 2 笔（读数据晚一拍，只核水位）
        seg = "R2"; color = "NEU";
        for (i = 0; i < 2; i = i + 1) begin
            rd_en = 1; tick;
        end
        rd_en = 0; tick; expect_level(3);

        // 填到满（深度 8，当前 3，再写 5）
        seg = "FILL8"; color = "NEU";
        for (i = 0; i < 5; i = i + 1) begin
            wr_en = 1; wr_data = 8'hA0 + i; tick;
        end
        wr_en = 0; tick; expect_level(8);
        if (!full) begin $display("FAIL full"); fail = fail + 1; end
        if (!almost_full) begin $display("FAIL almost_full"); fail = fail + 1; end

        // 满写不得涨水位
        seg = "FULLWR"; color = "NEU";
        seen_level = level;
        wr_en = 1; wr_data = 8'hFF; tick; wr_en = 0; tick;
        if (level !== seen_level) begin $display("FAIL full-write"); fail = fail + 1; end

        // 同拍读写（满态）：读出腾位后写口可入，水位仍满
        seg = "SIMRW"; color = "NEU";
        wr_en = 1; wr_data = 8'h55; rd_en = 1; tick;
        wr_en = 0; rd_en = 0; tick;
        expect_level(8);
        if (!full) begin $display("FAIL full after concurrent"); fail = fail + 1; end

        // 硬复位清零（A06）
        do_reset; expect_level(0);

        // 深度 16 简测
        seg = "D16W10"; color = "NEU";
        depth_sel = 2'd1;
        for (i = 0; i < 10; i = i + 1) begin
            wr_en = 1; wr_data = i[7:0]; tick;
        end
        wr_en = 0; tick; expect_level(10);
        if (almost_empty) begin $display("FAIL almost_empty should be low"); fail = fail + 1; end

        // 交错：写 4 读 4，水位回落仍为十
        seg = "D16X"; color = "NEU";
        for (i = 0; i < 4; i = i + 1) begin
            wr_en = 1; wr_data = 8'h30 + i; tick; wr_en = 0; tick;
            rd_en = 1; tick; rd_en = 0; tick;
        end
        expect_level(10);

        // 出到几乎空线附近（水位 3）
        seg = "D16AE"; color = "NEU";
        for (i = 0; i < 7; i = i + 1) begin
            rd_en = 1; tick;
        end
        rd_en = 0; tick; expect_level(3);
        if (!almost_empty) begin $display("FAIL almost_empty"); fail = fail + 1; end

        // 深度 32：连续 20 写入队
        do_reset;
        seg = "D32W20"; color = "NEU";
        depth_sel = 2'd2;
        for (i = 0; i < 20; i = i + 1) begin
            wr_en = 1; wr_data = 8'h40 + i; tick;
        end
        wr_en = 0; tick; expect_level(20);

        // 出 8 笔，深环留 12（邻档隔离的背景数据）
        seg = "D32R8"; color = "NEU";
        for (i = 0; i < 8; i = i + 1) begin
            rd_en = 1; tick;
        end
        rd_en = 0; tick; expect_level(12);

        // ===== 邻档禁串：软清浅环，深环数据不得被误清 =====
        seg = "NB-PRE"; color = "NEU";
        depth_sel = 2'd0;                 // 切到浅环，深环保留 12
        do_write(8'hC0);
        do_write(8'hC1);
        do_write(8'hC2);
        do_write(8'hC3);                  // 浅环半满（水位 4）
        expect_level(4);
        do_read;                          // 正常读一次，读寄存器载入队头 0xC0
        expect_level(3);
        mark_dirty = 8'hC0;
        do_flush;                         // 只软清浅环
        // 软清脉冲后：水位归零、空真、满假（绿态，同拍四件一致由 tick 行导出）
        expect_level(0);
        if (!empty)  begin $display("FAIL softflush empty not set"); fail = fail + 1; end
        if (full)    begin $display("FAIL softflush full still set"); fail = fail + 1; end
        if (flush !== 1'b0) begin $display("FAIL flush not one-shot"); fail = fail + 1; end

        // 红态：清后首读仍是脏数；空读不下水，水位仍零（清与脏两说并存）
        seg = "DIRTYRD"; color = "RED";
        do_read;
        expect_level(0);
        if (!empty) begin $display("FAIL dirty read lowered level"); fail = fail + 1; end
        if (rd_data !== mark_dirty[7:0]) begin
            $display("FAIL dirty data got=%02h exp=%02h", rd_data, mark_dirty[7:0]); fail = fail + 1;
        end

        // 回切深环：邻档数据应原样保留 12，未被浅环软清误伤
        seg = "NB-CHK"; color = "NEU";
        depth_sel = 2'd2; tick;
        expect_level(12);
        if (empty) begin $display("FAIL neighbor deep ring wrongly cleared"); fail = fail + 1; end

        // 中环十写不得冲掉本轮软清归零结论：在中环跑 A07，深环仍守 12
        seg = "MIDW10"; color = "NEU";
        depth_sel = 2'd1;
        for (i = 0; i < 10; i = i + 1) begin
            wr_en = 1; wr_data = 8'h70 + i; tick;
        end
        wr_en = 0; tick; expect_level(10);
        depth_sel = 2'd2; tick;
        expect_level(12);                 // 深环结论未被中环写冲掉

        // ===== 软清段 vs 硬复位对照段：首段占用轨迹成对可对拍 =====
        depth_sel = 2'd0;
        do_reset;
        seg = "SFILL"; color = "NEU";
        do_write(8'hB0); do_write(8'hB1); do_write(8'hB2); do_write(8'hB3);
        expect_level(4);                  // 半满打软清
        do_flush;
        expect_level(0);
        // 软清后：五写入队 + 半出队（沿 A04 口径：水位五出两笔落三），逐拍记录水位轨迹
        seg = "S-POST"; color = "GRN";
        traj_n = 0;
        for (i = 0; i < 5; i = i + 1) begin
            do_write(8'hD0 + i);
            soft_traj[traj_n] = level; traj_n = traj_n + 1;
        end
        for (i = 0; i < 2; i = i + 1) begin
            do_read;
            soft_traj[traj_n] = level; traj_n = traj_n + 1;
        end
        expect_level(3);

        // 硬复位对照段：同样五写半出队，记录轨迹
        do_reset;
        seg = "H-REF"; color = "NEU";
        traj_n = 0;
        for (i = 0; i < 5; i = i + 1) begin
            do_write(8'hD0 + i);
            hard_traj[traj_n] = level; traj_n = traj_n + 1;
        end
        for (i = 0; i < 2; i = i + 1) begin
            do_read;
            hard_traj[traj_n] = level; traj_n = traj_n + 1;
        end
        expect_level(3);

        // 成对对拍：两段首段占用轨迹必须逐拍一致
        seg = "CMP"; color = "NEU";
        tick;
        for (i = 0; i < traj_n; i = i + 1) begin
            if (soft_traj[i] !== hard_traj[i]) begin
                $display("FAIL traj mismatch idx=%0d soft=%0d hard=%0d", i, soft_traj[i], hard_traj[i]);
                fail = fail + 1;
            end
        end
        if (traj_n !== 7) begin $display("FAIL traj len=%0d", traj_n); fail = fail + 1; end

        // 软清后新写入队须盖旧数：写一笔再读，读回应为新数而非脏数
        seg = "COVER"; color = "GRN";
        do_flush;
        expect_level(0);
        do_write(8'hE7);
        do_read;
        if (rd_data !== 8'hE7) begin
            $display("FAIL write did not cover dirty got=%02h", rd_data); fail = fail + 1;
        end

        seg = "DONE"; color = "NEU";
        tick;
        if (fail == 0) $display("PASS all");
        else $display("FAIL count=%0d", fail);
        $display("END ringfifo tb");
        $finish;
    end

    // 看门狗，防死循环
    initial begin
        #100000;
        $display("FAIL watchdog timeout");
        $finish;
    end
endmodule
