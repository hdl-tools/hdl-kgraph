// #408's milder form: both branches declare `d`. The text parses; the copy
// from the branch a compile without defines skips gives way.
module top(
  input logic ca, cb,
`ifdef SYNTHESIS
  input logic d,
`else
  input logic d,
  input logic dbg,
`endif
  output logic q
);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

// The skipped copy second (`ifndef: the first branch is the selected one).
module top2(
  input logic ca, cb,
`ifndef SYNTHESIS
  input logic d,
`else
  input logic d,
  input logic scan,
`endif
  output logic q
);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
