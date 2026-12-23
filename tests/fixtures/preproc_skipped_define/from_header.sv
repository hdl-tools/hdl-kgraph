`include "cfg.svh"
module from_header(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
`ifndef NO_BODY
  always_ff @(posedge clk_b) q <= a_q;
`endif
endmodule
