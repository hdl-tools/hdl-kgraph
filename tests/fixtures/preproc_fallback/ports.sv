// #408: port lists whose branches end differently (no comma before `else):
// the two lists side by side parse since #735.
module top(
  input logic ca, cb,
`ifdef SYNTHESIS
  input logic d,
  output logic q
`else
  input logic d,
  output logic q,
  output logic dbg
`endif
);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
  assign dbg = q;
endmodule
