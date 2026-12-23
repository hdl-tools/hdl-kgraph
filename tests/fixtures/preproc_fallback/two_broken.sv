// #440: two conditionals break the text, one with a stub branch, one with port
// lists that end differently, and the one between them does not.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif

module middle(input logic ca, cb, d, output logic q);
`ifdef FAST
  fast_leaf m (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf m (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule

module last(
  input logic ca, cb, d,
`ifdef SYNTHESIS
  output logic q
`else
  output logic q,
  output logic dbg
`endif
);
  leaf w (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
