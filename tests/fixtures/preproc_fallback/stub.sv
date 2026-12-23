// #408: the stub branch closes the module early. Both-branches mode used to
// keep it, so `top` ended at the first `endmodule` and lost `u`.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
