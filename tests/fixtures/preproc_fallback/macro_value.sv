// #440: only the skipped branch defines a macro (#511), whose use does not parse.
`ifdef GATES
`define EXTRA leaf spare (
`endif
module top(input logic ca, cb, d, output logic q);
  `EXTRA
`ifdef FAST
  fast_leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule
