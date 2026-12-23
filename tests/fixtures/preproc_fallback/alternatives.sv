// #441: as broken.sv, with alternatives of `top.u` and `other.v` in skipped
// branches, which the selected branches do not have.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  stub_leaf s (.d(d), .q(q));
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif

module other(input logic ca, cb, d, output logic q);
`ifdef FAST fast_leaf v (.d(d), .q(q)); `else leaf v (.ca(ca), .cb(cb), .d(d), .q(q)); `endif
  assign = ;
endmodule
