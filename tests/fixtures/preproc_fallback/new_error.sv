// #441: only the skipped branch defines `AND, so the selected branches have an
// error on line 25 that the both-branches text has not. It has fewer in all.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif

`ifdef HAS_AND
`define AND &
`endif

module top2(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
module other(input logic a, b, output logic y);
  assign y = a `AND b;
endmodule
module bad(input logic a);
  assign = ;
endmodule
