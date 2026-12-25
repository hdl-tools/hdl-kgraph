// #570: the gray pointers of a FIFO through one synchronizer of one bit per bit.
module fifo_loop (input logic wclk, input logic rclk, input logic wen, input logic ren,
  input logic [7:0] wdata, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d, wg_s, rg_s;
  logic full, empty;
  assign full = wgray_q == {~rg_s[2:1], rg_s[0]};
  assign empty = rgray_q == wg_s;
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(ren & ~empty);
  always_ff @(posedge wclk) begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk) begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  for (genvar g = 0; g < 3; g++) begin : g_ptr
    sync1 u_w (.clk(rclk), .d(wgray_q[g]), .q(wg_s[g]));
    sync1 u_r (.clk(wclk), .d(rgray_q[g]), .q(rg_s[g]));
  end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  always_ff @(posedge rclk) if (ren & ~empty) q <= mem[rbin_q[1:0]];
endmodule

module fifo_deep (input logic wclk, input logic rclk, input logic wen, input logic ren,
  input logic [7:0] wdata, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d, wg_s, rg_s;
  logic full, empty;
  assign full = wgray_q == {~rg_s[2:1], rg_s[0]};
  assign empty = rgray_q == wg_s;
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(ren & ~empty);
  always_ff @(posedge wclk) begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk) begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  for (genvar g = 0; g < 3; g++) begin : g_ptr
    sync1_wrap u_w (.clk(rclk), .d(wgray_q[g]), .q(wg_s[g]));
    sync1_wrap u_r (.clk(wclk), .d(rgray_q[g]), .q(rg_s[g]));
  end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  always_ff @(posedge rclk) if (ren & ~empty) q <= mem[rbin_q[1:0]];
endmodule

module fifo_array (input logic wclk, input logic rclk, input logic wen, input logic ren,
  input logic [7:0] wdata, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d, wg_s, rg_s;
  logic full, empty;
  assign full = wgray_q == {~rg_s[2:1], rg_s[0]};
  assign empty = rgray_q == wg_s;
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(ren & ~empty);
  always_ff @(posedge wclk) begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk) begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  sync1 u_w [2:0] (.clk(rclk), .d(wgray_q), .q(wg_s));
  sync1 u_r [2:0] (.clk(wclk), .d(rgray_q), .q(rg_s));
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  always_ff @(posedge rclk) if (ren & ~empty) q <= mem[rbin_q[1:0]];
endmodule

module fifo_binary (input logic wclk, input logic rclk, input logic wen, input logic ren,
  input logic [7:0] wdata, output logic [7:0] q);
  logic [7:0] mem [4];
  logic [2:0] wbin_q, wgray_q, wbin_d, rbin_q, rgray_q, rbin_d, wg_s, rg_s;
  logic full, empty;
  assign full = wgray_q == {~rg_s[2:1], rg_s[0]};
  assign empty = rgray_q == wg_s;
  assign wbin_d = wbin_q + 3'(wen & ~full);
  assign rbin_d = rbin_q + 3'(ren & ~empty);
  always_ff @(posedge wclk) begin wbin_q <= wbin_d; wgray_q <= wbin_d ^ (wbin_d >> 1); end
  always_ff @(posedge rclk) begin rbin_q <= rbin_d; rgray_q <= rbin_d ^ (rbin_d >> 1); end
  for (genvar g = 0; g < 3; g++) begin : g_ptr
    sync1 u_w (.clk(rclk), .d(wbin_q[g]), .q(wg_s[g]));
    sync1 u_r (.clk(wclk), .d(rbin_q[g]), .q(rg_s[g]));
  end
  always_ff @(posedge wclk) if (wen & ~full) mem[wbin_q[1:0]] <= wdata;
  always_ff @(posedge rclk) if (ren & ~empty) q <= mem[rbin_q[1:0]];
endmodule
