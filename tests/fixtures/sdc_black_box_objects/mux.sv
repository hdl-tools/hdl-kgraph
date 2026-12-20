// #282: a set_case_analysis / set_false_path object on the output pin of a
// cell the corpus does not parse (a black box) names the net bound to it.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic sel, gclk, a_q;
  bbcell u_bb(.A(d), .Y(sel));
  assign gclk = sel ? clk_b : clk_a;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge gclk) q <= a_q;
endmodule
