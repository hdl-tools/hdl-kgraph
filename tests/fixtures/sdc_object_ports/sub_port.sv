// #281: the issue's example: top has no port x; sub does.
module sub(input logic clk_b, input logic x, output logic q);
  always_ff @(posedge clk_b) q <= x;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  sub u_sub(.clk_b(clk_b), .x(a_q), .q(q));
endmodule
