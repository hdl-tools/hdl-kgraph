// #397: a flattened instance prefix (u_x_y_z) reads as two instance paths
// (u_x/y_z, u_x_y/z), but only u_x/y_z holds n (net, register, port e), so
// an object naming n under it names exactly one of them.
module leaf_a (input logic ca, cb, d, e, output logic q);
  logic n;
  always_ff @(posedge ca) n <= d ^ e;
  always_ff @(posedge cb) q <= n;  // unsynchronized ca -> cb
endmodule

module leaf_b (input logic ca, cb, d, output logic q);
  logic m;
  always_ff @(posedge ca) m <= d;
  always_ff @(posedge cb) q <= m;  // unsynchronized ca -> cb
endmodule

module mid_a (input logic ca, cb, d, output logic q);
  leaf_a y_z (.ca(ca), .cb(cb), .d(d), .e(d), .q(q));
endmodule

module mid_b (input logic ca, cb, d, output logic q);
  leaf_b z (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

module top (input logic ca, cb, d0, d1, output logic q0, q1);
  mid_a u_x   (.ca(ca), .cb(cb), .d(d0), .q(q0));  // u_x/y_z/n exists
  mid_b u_x_y (.ca(ca), .cb(cb), .d(d1), .q(q1));  // u_x_y/z/n does not
endmodule
