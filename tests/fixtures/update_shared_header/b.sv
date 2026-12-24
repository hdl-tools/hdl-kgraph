module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_b) a_q <= d;
  `include "cap.svh"
endmodule
