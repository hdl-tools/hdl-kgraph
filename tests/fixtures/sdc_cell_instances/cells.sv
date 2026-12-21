// #329: set_false_path objects naming a hierarchical instance (get_cells u_sync).
// a_q (clk_a) crosses into the flop of u_sync (clk_b); the flop of u_src/u_in
// (clk_a) launches s_q, captured in top (clk_b); r_n (clk_a) crosses into the
// reset of the flop of u_rst (clk_b), a reset-domain crossing too. u_comb
// holds no flop.
module sub(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module src(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module wrap(input logic clk, input logic d, output logic q);
  src u_in(.clk(clk), .d(d), .q(q));
endmodule

module rsub(input logic clk, input logic rst_n, input logic d, output logic q);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 1'b0;
    else q <= d;
endmodule

module comb(input logic i, output logic o);
  assign o = i;
endmodule

module top(input logic clk_a, input logic clk_b, input logic d,
           output logic q, output logic r, output logic rq, output logic o);
  logic a_q, s_q, r_n;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_a) r_n <= d;
  sub u_sync(.clk(clk_b), .d(a_q), .q(q));
  wrap u_src(.clk(clk_a), .d(d), .q(s_q));
  always_ff @(posedge clk_b) r <= s_q;
  rsub u_rst(.clk(clk_b), .rst_n(r_n), .d(d), .q(rq));
  comb u_comb(.i(d), .o(o));
endmodule
