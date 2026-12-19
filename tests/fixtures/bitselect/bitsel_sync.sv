// #224: port actuals that select bits of a net (`.q_o(x[s])`) join the net.
//  * bs_top  — a generate loop of N two-flop synchronizers, each writing one
//    bit x[s] from src_q[s]: x is driven (in clk_b) by every synchronizer, so
//    logic of x read in clk_b crosses nothing, and logic of x read in clk_c is
//    a clk_b -> clk_c crossing launched by the synchronizers' output flop.
//  * bs_part — the same with genvar part-selects (`y[i*W +: W]`, W a
//    parameter) and a constant part-select (`z[1:0]`).
//  * bs_mixed — x driven bit-wise by a synchronizer (clk_b) and by a plain
//    clk_a register: x is synchronized only if all its drivers are, so its
//    clk_b reader still sees the clk_a driver.

module bs_sync (input logic clk_i, input logic d_i, output logic q_o);
  logic meta_q;
  always_ff @(posedge clk_i) begin
    meta_q <= d_i;
    q_o <= meta_q;
  end
endmodule

module bs_top #(parameter int N = 4) (
  input logic clk_a, input logic clk_b, input logic clk_c,
  input logic [N-1:0] src_i, output logic all_b, output logic any_c);
  logic [N-1:0] src_q;
  logic [N-1:0] x;
  logic x_any;
  always_ff @(posedge clk_a) src_q <= src_i;
  genvar s;
  generate
    for (s = 0; s < N; s++) begin : g_sync
      bs_sync u_sync (.clk_i(clk_b), .d_i(src_q[s]), .q_o(x[s]));
    end
  endgenerate
  always_ff @(posedge clk_b) all_b <= &x;
  assign x_any = |x;
  always_ff @(posedge clk_c) any_c <= x_any;
endmodule

module bs_part #(parameter int W = 1) (
  input logic clk_a, input logic clk_b, input logic clk_c,
  input logic [2*W-1:0] src_i, output logic [2*W-1:0] y_c, output logic [1:0] z_c);
  logic [2*W-1:0] src_q, y;
  logic [1:0] z;
  always_ff @(posedge clk_a) src_q <= src_i;
  for (genvar i = 0; i < 2; i++) begin : g_sync
    bs_sync u_sync (.clk_i(clk_b), .d_i(src_q[i*W +: W]), .q_o(y[i*W +: W]));
  end
  bs_sync u_const (.clk_i(clk_b), .d_i(src_q[0]), .q_o(z[1:0]));
  always_ff @(posedge clk_c) y_c <= y;
  always_ff @(posedge clk_c) z_c <= z;
endmodule

module bs_mixed (
  input logic clk_a, input logic clk_b, input logic [1:0] src_i, output logic all_b);
  logic [1:0] src_q, x;
  always_ff @(posedge clk_a) src_q <= src_i;
  bs_sync u_sync (.clk_i(clk_b), .d_i(src_q[0]), .q_o(x[0]));
  always_ff @(posedge clk_a) x[1] <= src_q[1];
  always_ff @(posedge clk_b) all_b <= &x;
endmodule
