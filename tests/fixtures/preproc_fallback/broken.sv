// #408 boundary: the stub branch closes the module early, but the file has a
// real syntax error too, so the select-mode text does not parse either.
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
