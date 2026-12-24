// #535: `outer_hdr.svh` includes the file `HDR names.
`define HDR "body.svh"
module top(input logic ca, input logic cb, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  `include "outer_hdr.svh"
endmodule
