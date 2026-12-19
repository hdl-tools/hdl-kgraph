// #224: logic combining the read data of two gray-pointer async FIFOs (an AXI
// bridge's address and data FIFOs feeding one crossbar). Each FIFO's own read
// is `async_fifo` (#218); the combined `both` holds the other FIFO's memory in
// its cone, which is allowed once that memory is recognized: `async_fifo` too.

module bs_fifo_a (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q, output logic [7:0] rdata_o);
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
  assign rdata_o = rdata;
endmodule

module bs_fifo_b (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q, output logic [7:0] rdata_o);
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
  assign rdata_o = rdata;
endmodule

module bs_two_fifos (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take,
  output logic [7:0] qa, output logic [7:0] qb, output logic [7:0] q);
  logic [7:0] a_rdata, b_rdata, both;
  bs_fifo_a u_a (.wclk(wclk), .rclk(rclk), .wrst_n(wrst_n), .rrst_n(rrst_n), .wen(wen),
    .wdata(wdata), .take(take), .q(qa), .rdata_o(a_rdata));
  bs_fifo_b u_b (.wclk(wclk), .rclk(rclk), .wrst_n(wrst_n), .rrst_n(rrst_n), .wen(wen),
    .wdata(wdata), .take(take), .q(qb), .rdata_o(b_rdata));
  assign both = a_rdata ^ b_rdata;
  always_ff @(posedge rclk) q <= both;
endmodule
