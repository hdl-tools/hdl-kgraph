// The last one: `a_q` comes from clk_a, so the header's process is a crossing.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  `include "cap.svh"
endmodule
