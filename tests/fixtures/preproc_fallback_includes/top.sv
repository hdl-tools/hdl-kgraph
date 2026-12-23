// #484: with no defines, both `module top` headers stay, which does not parse,
// so the text with `ifdef FAST resolved is used. Only that one includes
// body.svh: in the first text the skipped branch defines NO_BODY.
`ifdef FAST
`define NO_BODY
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
`else
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
`endif
  logic a_q, s;
  always_ff @(posedge clk_a) a_q <= d;
`ifndef NO_BODY
`include "body.svh"
`endif
endmodule
`undef NO_BODY
