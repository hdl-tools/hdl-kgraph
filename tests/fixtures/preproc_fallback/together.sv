// #440: `x` may have either initial value, but not both: each conditional
// parses alone. One of them gives way, the other keeps its branch.
module top(input logic ca, cb, d, output logic q);
  logic x
`ifdef INIT_A
  = 1'b0
`endif
`ifdef INIT_B
  = 1'b1
`endif
  ;
`ifdef FAST
  fast_leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule
