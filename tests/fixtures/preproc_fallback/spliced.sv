// #440: a broken and a balanced conditional in a header (lines of the header),
// and a balanced one here.
module top(input logic ca, cb, d, output logic q);
`include "spliced.svh"
`ifdef FAST
  fast_leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule
