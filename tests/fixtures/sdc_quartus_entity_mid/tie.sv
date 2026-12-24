// #513: as base.sv, a register sel gates each crossing.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q, sel, x;
  always_ff @(posedge ca) begin a_q <= d; sel <= d; end
  always_ff @(posedge cb) q <= x;
  assign x = sel ? a_q : 1'b0;
endmodule
module other(input logic ca, cb, d, output logic q);
  logic a_q, sel, x;
  always_ff @(posedge ca) begin a_q <= d; sel <= d; end
  always_ff @(posedge cb) q <= x;
  assign x = sel ? a_q : 1'b0;
endmodule
module wrap(input logic ca, cb, d, output logic q);
  other p (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, d, e, output logic q, r);
  leaf p    (.ca(ca), .cb(cb), .d(d), .q(q));
  wrap leaf (.ca(ca), .cb(cb), .d(e), .q(r));
endmodule
