// #408 control: whole-module alternatives. Both-branches text parses (two
// `top` definitions, one conditional); no warning, no fallback.
`ifdef FAST
module top(input logic ca, cb, d, output logic q);
  assign q = d;
endmodule
`else
module top(input logic ca, cb, d, output logic q);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
