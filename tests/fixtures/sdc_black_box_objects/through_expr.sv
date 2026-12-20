// #282: the black-box pin is bound to an expression: it names no whole net,
// so a false path through it covers nothing.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q, output logic y);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  bbbuf u_bb(.A(~a_q), .Y(y));
  always_ff @(posedge clk_b) q <= a_q;
endmodule
