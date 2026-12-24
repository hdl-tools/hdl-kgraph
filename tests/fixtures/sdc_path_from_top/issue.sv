// #647: p, and so p/r, is in mid only, which top instantiates as x and y.
module leaf(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) q <= r;
endmodule
module mid(input logic ca, cb, d, output logic q);
  leaf p (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, d, e, output logic q1, q2);
  mid x (.ca(ca), .cb(cb), .d(d), .q(q1));
  mid y (.ca(ca), .cb(cb), .d(e), .q(q2));
endmodule
