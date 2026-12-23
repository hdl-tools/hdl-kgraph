// #441 boundary: the only error is in shared code, so the selected branches
// have it too, and the both-branches text keeps its alternative `v`.
module top(input logic ca, cb, d, output logic q);
`ifdef FAST
  leaf v (.ca(cb), .cb(ca), .d(d), .q(q));
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
  assign = ;
endmodule
