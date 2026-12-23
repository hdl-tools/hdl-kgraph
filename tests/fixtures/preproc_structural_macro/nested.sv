// #442: the inner conditional breaks the skipped branch of the outer one
// through a macro. Only the inner one gives way: `v` stays as an alternative.
`define END_STUB endmodule
module top(input logic ca, cb, d, output logic q);
`ifdef FAST
  fast_leaf v (.ca(ca), .cb(cb), .d(d), .q(q));
`ifdef TB_STUB
`END_STUB
`else
  wire inner;
`endif
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule
