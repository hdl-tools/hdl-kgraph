// #442: the macro comes from a header, and its text goes through another one.
`include "stub_macros.svh"
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
`END_STUB
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
