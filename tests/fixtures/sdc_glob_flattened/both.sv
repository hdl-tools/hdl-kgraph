// #418: {u_x_*/n} matches the real u_x_y (leaf_c, holds n) and reads as the
// flattened u_x/y_z/n (leaf_a): the real one is named, the flattened is not.
module leaf_a (input logic ca, cb, d, output logic q);
  logic n;
  always_ff @(posedge ca) n <= d;
  always_ff @(posedge cb) q <= n;
endmodule
module leaf_c (input logic ca, cb, d, output logic q);
  logic n;
  always_ff @(posedge ca) n <= !d;
  always_ff @(posedge cb) q <= n;
endmodule
module leaf_b (input logic ca, cb, d, output logic q);
  logic m;
  always_ff @(posedge ca) m <= d;
  always_ff @(posedge cb) q <= m;
endmodule
module mid (input logic ca, cb, d, output logic q);
  leaf_a y_z (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top (input logic ca, cb, d0, output logic q0, q1);
  mid u_x (.ca(ca), .cb(cb), .d(d0), .q(q0));
  leaf_c u_x_y (.ca(ca), .cb(cb), .d(d0), .q(q1));
endmodule
