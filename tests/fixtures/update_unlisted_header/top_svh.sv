// #543: a filelist may leave `body.svh` out.
module top(input logic ca, input logic cb, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  `include "body.svh"
endmodule
