// #484: with no defines, both `module top` headers stay, which does not parse,
// so the text with `ifdef FAST resolved is used. Only that one includes
// body.svh: in the first text the skipped branch sets HDR to fast.svh.
`define HDR "body.svh"
`ifdef FAST
`define HDR "fast.svh"
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
`else
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
`endif
  logic a_q, s;
  always_ff @(posedge clk_a) a_q <= d;
`include `HDR
endmodule
