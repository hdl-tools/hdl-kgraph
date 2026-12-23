// #440: the skipped branch only defines a macro, whose use does not parse.
`ifndef GATES
`define DELAY
`else
`define DELAY #(
`endif
module top(input logic ca, cb, d, output logic q);
  assign `DELAY q = d;
`ifdef FAST
  fast_leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule
