`include "config.svh"
module top (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CAP_CLK) q <= a_q;
endmodule
