// #440: one `elsif branch breaks its chain, which gives way as a whole; the
// other chain keeps both of its alternatives.
module top(input logic ca, cb, d, output logic q);
`ifdef FAST
  fast_leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`elsif TB_STUB
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
`ifdef ONE
  fast_leaf one (.ca(ca), .cb(cb), .d(d), .q(q));
`elsif TWO
  fast_leaf two (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf three (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule
