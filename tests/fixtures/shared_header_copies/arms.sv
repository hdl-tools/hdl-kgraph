// Both branches define `top` and include the header in it. The selected one
// (no macro is defined) has the crossing.
`ifdef FPGA
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_b) a_q <= d;
  `include "cap.svh"
endmodule
`else
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  `include "cap.svh"
endmodule
`endif
