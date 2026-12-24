module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  `include "launch.svh"
  always_ff @(posedge clk_a) q <= a_q;
endmodule
