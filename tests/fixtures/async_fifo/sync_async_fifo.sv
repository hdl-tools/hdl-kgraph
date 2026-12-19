// #218: data read out of a gray-pointer async FIFO's memory. Recognized from
// the memory (written at the write pointer, read at the read pointer, both
// pointers gray-synchronized each way) whatever the reader does with the data
// or however `empty` is built: every `rdata` (and `mem` when the read is
// registered) is `async_fifo`, and the pointers stay `gray`.

module afifo_comb_empty (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d;
  logic [2:0] wg_s0, wg_s1, rg_s0, rg_s1;
  logic full, empty;
  logic [7:0] rdata;
  assign full  = (wgray_q == {~rg_s1[2:1], rg_s1[0]});
  assign empty = (rgray_q == wg_s1);
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(take & ~empty);
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin wbin_q <= '0; wgray_q <= '0; end
    else begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin rbin_q <= '0; rgray_q <= '0; end
    else begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin wg_s0 <= '0; wg_s1 <= '0; end
    else begin wg_s0 <= wgray_q; wg_s1 <= wg_s0; end
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin rg_s0 <= '0; rg_s1 <= '0; end
    else begin rg_s0 <= rgray_q; rg_s1 <= rg_s0; end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  assign rdata = mem[rbin_q[1:0]];
  always_ff @(posedge rclk) if (take & ~empty) q <= rdata;
endmodule

module afifo_reg_empty (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d;
  logic [2:0] wg_s0, wg_s1, rg_s0, rg_s1;
  logic full, empty;
  logic [7:0] rdata;
  assign full  = (wgray_q == {~rg_s1[2:1], rg_s1[0]});
  always_ff @(posedge rclk) empty <= ((rbin_d ^ (rbin_d >> 1)) == wg_s1);
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(take & ~empty);
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin wbin_q <= '0; wgray_q <= '0; end
    else begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin rbin_q <= '0; rgray_q <= '0; end
    else begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin wg_s0 <= '0; wg_s1 <= '0; end
    else begin wg_s0 <= wgray_q; wg_s1 <= wg_s0; end
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin rg_s0 <= '0; rg_s1 <= '0; end
    else begin rg_s0 <= rgray_q; rg_s1 <= rg_s0; end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  assign rdata = mem[rbin_q[1:0]];
  always_ff @(posedge rclk) if (take & ~empty) q <= rdata;
endmodule

module afifo_logic (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d;
  logic [2:0] wg_s0, wg_s1, rg_s0, rg_s1;
  logic full, empty;
  logic [7:0] rdata;
  assign full  = (wgray_q == {~rg_s1[2:1], rg_s1[0]});
  assign empty = (rgray_q == wg_s1);
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(take & ~empty);
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin wbin_q <= '0; wgray_q <= '0; end
    else begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin rbin_q <= '0; rgray_q <= '0; end
    else begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin wg_s0 <= '0; wg_s1 <= '0; end
    else begin wg_s0 <= wgray_q; wg_s1 <= wg_s0; end
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin rg_s0 <= '0; rg_s1 <= '0; end
    else begin rg_s0 <= rgray_q; rg_s1 <= rg_s0; end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  assign rdata = mem[rbin_q[1:0]];
  always_ff @(posedge rclk) if (take & ~empty) q <= rdata ^ 8'h5a;
endmodule

module afifo_reg_empty_logic (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d;
  logic [2:0] wg_s0, wg_s1, rg_s0, rg_s1;
  logic full, empty;
  logic [7:0] rdata;
  assign full  = (wgray_q == {~rg_s1[2:1], rg_s1[0]});
  always_ff @(posedge rclk) empty <= ((rbin_d ^ (rbin_d >> 1)) == wg_s1);
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(take & ~empty);
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin wbin_q <= '0; wgray_q <= '0; end
    else begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin rbin_q <= '0; rgray_q <= '0; end
    else begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin wg_s0 <= '0; wg_s1 <= '0; end
    else begin wg_s0 <= wgray_q; wg_s1 <= wg_s0; end
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin rg_s0 <= '0; rg_s1 <= '0; end
    else begin rg_s0 <= rgray_q; rg_s1 <= rg_s0; end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  assign rdata = mem[rbin_q[1:0]];
  always_ff @(posedge rclk) if (take & ~empty) q <= rdata ^ 8'h5a;
endmodule

module afifo_deep_logic (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d;
  logic [2:0] wg_s0, wg_s1, rg_s0, rg_s1;
  logic full, empty;
  logic [7:0] rdata;
  assign full  = (wgray_q == {~rg_s1[2:1], rg_s1[0]});
  assign empty = (rgray_q == wg_s1);
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(take & ~empty);
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin wbin_q <= '0; wgray_q <= '0; end
    else begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin rbin_q <= '0; rgray_q <= '0; end
    else begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin wg_s0 <= '0; wg_s1 <= '0; end
    else begin wg_s0 <= wgray_q; wg_s1 <= wg_s0; end
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin rg_s0 <= '0; rg_s1 <= '0; end
    else begin rg_s0 <= rgray_q; rg_s1 <= rg_s0; end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  logic [7:0] x1, x2;
  assign rdata = mem[rbin_q[1:0]];
  assign x1 = rdata ^ 8'h5a;
  assign x2 = {x1[3:0], x1[7:4]} + 8'd1;
  always_ff @(posedge rclk) if (take & ~empty) q <= x2;
endmodule

module afifo_reg_read (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d;
  logic [2:0] wg_s0, wg_s1, rg_s0, rg_s1;
  logic full, empty;
  logic [7:0] rdata;
  assign full  = (wgray_q == {~rg_s1[2:1], rg_s1[0]});
  assign empty = (rgray_q == wg_s1);
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(take & ~empty);
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin wbin_q <= '0; wgray_q <= '0; end
    else begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin rbin_q <= '0; rgray_q <= '0; end
    else begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin wg_s0 <= '0; wg_s1 <= '0; end
    else begin wg_s0 <= wgray_q; wg_s1 <= wg_s0; end
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin rg_s0 <= '0; rg_s1 <= '0; end
    else begin rg_s0 <= rgray_q; rg_s1 <= rg_s0; end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  always_ff @(posedge rclk) if (take & ~empty) q <= mem[rbin_q[1:0]];
  assign rdata = '0;
endmodule
