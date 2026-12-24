// #543: `body.inc` has no HDL suffix, so it is no source file.
module top(input logic ca, input logic cb, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  `include "body.inc"
endmodule
