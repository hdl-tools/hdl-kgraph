// #418: globs in several steps. u_c1 is a real instance and u/c1 flattened;
// each holds u_x/y_z/n and a real u_x_y without n.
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
module cl (input logic ca, cb, d, output logic q0, q1);
  mid u_x (.ca(ca), .cb(cb), .d(d), .q(q0));
  leaf_b u_x_y (.ca(ca), .cb(cb), .d(d), .q(q1));
endmodule
module deep (input logic ca, cb, d, output logic q0, q1);
  cl c1 (.ca(ca), .cb(cb), .d(d), .q0(q0), .q1(q1));
endmodule
module top (input logic ca, cb, d0, output logic [7:0] q);
  cl u_c1 (.ca(ca), .cb(cb), .d(d0), .q0(q[0]), .q1(q[1]));
  cl u_c2 (.ca(ca), .cb(cb), .d(d0), .q0(q[2]), .q1(q[3]));
  deep u (.ca(ca), .cb(cb), .d(d0), .q0(q[4]), .q1(q[5]));
endmodule
