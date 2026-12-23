// The branch that is read is the last one of an `elsif chain.
`ifdef FAST
`define NO_BODY
`endif
module chain(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
`ifdef OTHER_CORE
  assign q = d;
`elsif NO_BODY
  assign q = 1'b0;
`else
  always_ff @(posedge clk_b) q <= a_q;
`endif
endmodule
