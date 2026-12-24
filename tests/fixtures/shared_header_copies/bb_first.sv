// `bb` is a black box. Its pin A is on another net here than in bb_last.sv.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q, b_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_a) b_q <= d;
  always_ff @(posedge clk_b) q <= b_q;
  `include "bb.svh"
endmodule
