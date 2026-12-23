// #440: two independent conditionals. Only the first breaks the both-branches
// text, so `other` keeps its alternative `u_alt`.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif

module other(input logic ca, cb, d, output logic q);
`ifdef FAST
  fast_leaf u_alt (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf u_alt (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule
