// #340: set_false_path -through [get_cells U], a hierarchical instance read
// as the paths through its pins. Every flop of top is on clk_a (launch) or
// clk_b (capture).
//   po  a_q -> u_buf (comb) -> x -> o1          passes through u_buf
//   y   b_q -> y -> o2                          passes through no instance
//   m   c_q -> u_alt (comb) -> z -> m -> o3,
//       and c_q -> m directly                   through u_alt on some paths
//   sq  the flop in u_src -> s_q -> o4          launched under u_src
//   dd  e_q -> the flop in u_dst                captured under u_dst
//   e_q e_q -> o9                               e_q also feeds u_dst only
//   bm  inside u_both, clk_a -> clk_b           between two flops under it
//   io  f_q -> u_wrap/u_in (comb) -> w -> o8    through a nested instance
//   rst_n  r_n -> the reset of the flop in u_rst, a reset-domain crossing
// u_tap is on no crossing's path.
module pass(input logic pi, output logic po);
  assign po = pi;
endmodule

module alt(input logic ai, output logic ao);
  assign ao = ai;
endmodule

module src(input logic clk, input logic sd, output logic sq);
  always_ff @(posedge clk) sq <= sd;
endmodule

module dst(input logic clk, input logic dd, output logic dq);
  always_ff @(posedge clk) dq <= dd;
endmodule

module both(input logic clk_a, input logic clk_b, input logic bd, output logic bq);
  logic bm;
  always_ff @(posedge clk_a) bm <= bd;
  always_ff @(posedge clk_b) bq <= bm;
endmodule

module inner(input logic ii, output logic io);
  assign io = ii;
endmodule

module wrap(input logic wi, output logic wo);
  inner u_in(.ii(wi), .io(wo));
endmodule

module rsub(input logic clk, input logic rst_n, input logic rd, output logic rq);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) rq <= 1'b0;
    else rq <= rd;
endmodule

module tap(input logic ti, output logic to);
  assign to = ~ti;
endmodule

module top(input logic clk_a, input logic clk_b, input logic d,
           output logic o1, output logic o2, output logic o3, output logic o4,
           output logic o5, output logic o6, output logic o7, output logic o8,
           output logic o9, output logic o10);
  logic a_q, b_q, c_q, e_q, f_q, r_n, x, y, z, m, s_q, w;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_a) b_q <= ~d;
  always_ff @(posedge clk_a) c_q <= d;
  always_ff @(posedge clk_a) e_q <= ~d;
  always_ff @(posedge clk_a) f_q <= d;
  always_ff @(posedge clk_a) r_n <= d;
  pass u_buf(.pi(a_q), .po(x));
  assign y = b_q;
  alt u_alt(.ai(c_q), .ao(z));
  assign m = z ^ c_q;
  src u_src(.clk(clk_a), .sd(d), .sq(s_q));
  dst u_dst(.clk(clk_b), .dd(e_q), .dq(o5));
  both u_both(.clk_a(clk_a), .clk_b(clk_b), .bd(d), .bq(o6));
  wrap u_wrap(.wi(f_q), .wo(w));
  rsub u_rst(.clk(clk_b), .rst_n(r_n), .rd(d), .rq(o10));
  tap u_tap(.ti(d), .to(o7));
  always_ff @(posedge clk_b) o1 <= x;
  always_ff @(posedge clk_b) o2 <= y;
  always_ff @(posedge clk_b) o3 <= m;
  always_ff @(posedge clk_b) o4 <= s_q;
  always_ff @(posedge clk_b) o8 <= w;
  always_ff @(posedge clk_b) o9 <= e_q;
endmodule
