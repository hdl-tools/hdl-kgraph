// #440: the conditional in the text of STUB, on the line that uses it, breaks
// the text; the one in the text of LEAF does not. The condition of the first is
// an expression.
`define STUB \
`ifdef (TB && !GATES) \
  assign q = d; \
endmodule \
`else \
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q)); \
endmodule \
`endif
`define LEAF(name) \
`ifdef FAST \
  fast_leaf name (.ca(ca), .cb(cb), .d(d), .q(q)); \
`else \
  leaf name (.ca(ca), .cb(cb), .d(d), .q(q)); \
`endif

module top(input logic ca, cb, d, output logic q);
`STUB

module other(input logic ca, cb, d, output logic q);
`LEAF(v)
endmodule
