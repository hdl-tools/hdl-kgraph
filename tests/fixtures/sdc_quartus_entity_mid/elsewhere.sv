// #513: m holds an instance leaf holding a p; the p of the module leaf is in n.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module other(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module wrap(input logic ca, cb, d, output logic q);
  other p (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module mid(input logic ca, cb, d, output logic q);
  wrap leaf (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module nid(input logic ca, cb, d, output logic q);
  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, d, e, output logic q, r);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q));
  nid n (.ca(ca), .cb(cb), .d(e), .q(r));
endmodule
