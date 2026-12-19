// #224 with the per-instance expansion (#180): one synchronizer module used on
// two destination clocks in one design, so it is analysed per instance. Each
// generate loop writes its own bus: x is driven in clk_b, w in clk_c, and the
// links of one loop never reach the other's bus.

module bs_xsync (input logic clk_i, input logic d_i, output logic q_o);
  logic meta_q;
  always_ff @(posedge clk_i) begin
    meta_q <= d_i;
    q_o <= meta_q;
  end
endmodule

module bs_expand (
  input logic clk_a, input logic clk_b, input logic clk_c,
  input logic [1:0] src_i, output logic xb, output logic xc, output logic wb);
  logic [1:0] src_q, x, w;
  always_ff @(posedge clk_a) src_q <= src_i;
  for (genvar s = 0; s < 2; s++) begin : g_b
    bs_xsync u_b (.clk_i(clk_b), .d_i(src_q[s]), .q_o(x[s]));
  end
  for (genvar s = 0; s < 2; s++) begin : g_c
    bs_xsync u_c (.clk_i(clk_c), .d_i(src_q[s]), .q_o(w[s]));
  end
  always_ff @(posedge clk_b) xb <= &x;
  always_ff @(posedge clk_c) xc <= &x;
  always_ff @(posedge clk_b) wb <= &w;
endmodule
