// #441: the real error is in a header two modules include: one source line,
// two errors, reported at the header's line by both texts.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif

module one(input logic a);
`include "bad_body.svh"
endmodule

module two(input logic a);
`include "bad_body.svh"
endmodule
