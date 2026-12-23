// #418: the pin A of the black box u_x/bb (net a); the real u_x_y has none.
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
module xmid (input logic ca, cb, d, output logic q);
  logic a, y;
  always_ff @(posedge ca) a <= d;
  vend bb (.A(a), .Y(y));
  always_ff @(posedge cb) q <= a;
endmodule
module top (input logic ca, cb, d0, output logic q0, q1);
  xmid u_x (.ca(ca), .cb(cb), .d(d0), .q(q0));
  leaf_b u_x_y (.ca(ca), .cb(cb), .d(d0), .q(q1));
endmodule
