module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  localparam int N = 3;
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) q <= a_q;
  `include "arr.svh"
endmodule
