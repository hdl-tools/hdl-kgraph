// The header's flop is on clk_a, this one is not: a crossing.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  `include "launch.svh"
  always_ff @(posedge clk_b) q <= a_q;
endmodule
