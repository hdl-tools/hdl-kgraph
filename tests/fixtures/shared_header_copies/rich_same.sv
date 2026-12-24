module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  parameter bit EN = 1;
  logic a_q, t_q;
  always_ff @(posedge clk_b) a_q <= d;
  `include "rich.svh"
  assign q = t_q;
endmodule
