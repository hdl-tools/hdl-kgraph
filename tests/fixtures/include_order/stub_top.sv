// #443: the stub branch closes the module through a header that sorts first.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
`include "stub.svh"
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
