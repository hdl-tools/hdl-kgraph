// #441: the stub branch closes the module early, and line 13 is a real syntax
// error. The selected branches keep only that one, and `u`.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif

module other(input logic a);
  assign = ;
endmodule
