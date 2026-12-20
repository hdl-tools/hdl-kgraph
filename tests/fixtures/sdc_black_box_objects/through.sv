// #282: a crossing whose net is bound to an input pin of a black-box cell;
// a false path through that pin covers it.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q, output logic y);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  bbbuf u_bb(.A(a_q), .Y(y));
  always_ff @(posedge clk_b) q <= a_q;
endmodule
