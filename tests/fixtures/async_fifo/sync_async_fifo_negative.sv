// #218 negatives: the memory is not protected by gray pointers, so its read
// data stays unsynchronized. `empty` is registered, so the reader is not a
// `handshake` either.
//  * afifo_bin_ptr  — the binary pointers cross (multi_bit_n_flop);
//  * afifo_raw_ptr  — the pointers are compared raw, no synchronizer;
//  * afifo_wr_index — the read uses the write-domain pointer;
//  * afifo_other_index — the read index is a read-domain register unrelated
//    to the pointer that crosses back.

module afifo_bin_ptr (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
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
    else begin wg_s0 <= wbin_q; wg_s1 <= wg_s0; end
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin rg_s0 <= '0; rg_s1 <= '0; end
    else begin rg_s0 <= rbin_q; rg_s1 <= rg_s0; end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  assign rdata = mem[rbin_q[1:0]];
  always_ff @(posedge rclk) if (take & ~empty) q <= rdata;
endmodule

module afifo_raw_ptr (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
  input logic wen, input logic [7:0] wdata, input logic take, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d;
  logic full, empty;
  logic [7:0] rdata;
  assign full  = (wgray_q == {~rgray_q[2:1], rgray_q[0]});
  assign empty = (rgray_q == wgray_q);
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(take & ~empty);
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin wbin_q <= '0; wgray_q <= '0; end
    else begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin rbin_q <= '0; rgray_q <= '0; end
    else begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  assign rdata = mem[rbin_q[1:0]];
  always_ff @(posedge rclk) if (take & ~empty) q <= rdata;
endmodule

module afifo_wr_index (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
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
  assign rdata = mem[wbin_q[1:0]];
  always_ff @(posedge rclk) if (take & ~empty) q <= rdata;
endmodule

module afifo_other_index (input logic wclk, input logic rclk, input logic wrst_n, input logic rrst_n,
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
  logic [1:0] raddr_q;
  always_ff @(posedge rclk) raddr_q <= raddr_q + 2'd1;
  assign rdata = mem[raddr_q];
  always_ff @(posedge rclk) if (take & ~empty) q <= rdata;
endmodule
