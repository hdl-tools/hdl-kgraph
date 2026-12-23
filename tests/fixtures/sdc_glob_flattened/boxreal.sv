// #418: the real black box u_x_bb has a pin A (net a), and so has the parsed
// sink of the flattened u_x/y_z (net s).
module sink (input logic A, cb, output logic q);
  always_ff @(posedge cb) q <= A;
endmodule
module mid (input logic ca, cb, d, output logic q);
  logic s;
  always_ff @(posedge ca) s <= d;
  sink y_z (.A(s), .cb(cb), .q(q));
endmodule
module top (input logic ca, cb, d0, output logic q0, q1, y1);
  logic a;
  always_ff @(posedge ca) a <= d0;
  always_ff @(posedge cb) q1 <= a;
  mid u_x (.ca(ca), .cb(cb), .d(d0), .q(q0));
  vend u_x_bb (.A(a), .Y(y1));
endmodule
