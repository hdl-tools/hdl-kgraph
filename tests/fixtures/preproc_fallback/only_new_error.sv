// #441: only the skipped branch defines `AND, so the selected branches have an
// error on line 17 that the both-branches text has not. It has fewer in all.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
`define AND &
  assign = ;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif

module other(input logic a, b, output logic y);
  assign y = a
    ;
  logic z;
  assign z = a `AND b;
endmodule
