// #647: w/u_v/r and u/v/r; u_v/r fits only the first, which is further down.
module leaf(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) q <= r;
endmodule
module leaf2(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) q <= r;
endmodule
module mid(input logic ca, cb, d, output logic q);
  leaf u_v (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module m2(input logic ca, cb, d, output logic q);
  leaf2 v (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, d, e, output logic q1, q2);
  mid w (.ca(ca), .cb(cb), .d(d), .q(q1));
  m2 u (.ca(ca), .cb(cb), .d(e), .q(q2));
endmodule
