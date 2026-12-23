// #443: the stub branch closes the module through a header that sorts last.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
`include "zstub.svh"
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
