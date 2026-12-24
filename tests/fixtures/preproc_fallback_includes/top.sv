`undef HDR  // #484: only the text with `ifdef FAST resolved includes body.svh (see below)
`ifdef BODY
`define HDR "body.svh"
`endif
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
// With no defines, both `module top` headers stay, which does not parse, so the
// text with `ifdef FAST resolved is used. In the first text the last HDR is
// fast.svh. Skipped branches set both, or a use would have the other (#511).
