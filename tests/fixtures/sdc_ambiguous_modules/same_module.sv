// #521: as base.sv, both a leaf.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module wrap(input logic ca, cb, d, output logic q);
  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, cc, cd, d, output logic q, r);
  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));
  wrap w (.ca(cc), .cb(cd), .d(d), .q(r));
endmodule
