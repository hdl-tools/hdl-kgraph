// #396: a flattened instance prefix (u_x_y_z) that reads as two instance
// paths (u_x/y_z, u_x_y/z), so a get_nets / get_pins / register object
// under it names none of them. Their readings are paths, not instance
// paths; only the get_cells u_x_y_z instance reads as instance paths.
module leaf (input logic ca, cb, d, output logic q);
  logic n;
  always_ff @(posedge ca) n <= d;
  always_ff @(posedge cb) q <= n;  // unsynchronized ca -> cb
endmodule

module mid_a (input logic ca, cb, d, output logic q);
  leaf y_z (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

module mid_b (input logic ca, cb, d, output logic q);
  leaf z (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

module top (input logic ca, cb, d0, d1, output logic q0, q1);
  mid_a u_x   (.ca(ca), .cb(cb), .d(d0), .q(q0));  // u_x/y_z/n
  mid_b u_x_y (.ca(ca), .cb(cb), .d(d1), .q(q1));  // u_x_y/z/n
endmodule
