// #440, #511: the skipped branch replaces a macro. Its text would not parse here,
// but a use has the text of a compile without defines, so nothing falls back.
`ifndef GATES
`define DELAY
`else
`define DELAY #(
`endif
module top(input logic ca, cb, d, output logic q);
  assign `DELAY q = d;
`ifdef FAST
  fast_leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
endmodule
