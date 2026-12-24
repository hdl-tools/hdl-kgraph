// #535: the name of the included file comes from a macro.
`define HDR "body.svh"
module top(input logic ca, input logic cb, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  `include `HDR
endmodule
