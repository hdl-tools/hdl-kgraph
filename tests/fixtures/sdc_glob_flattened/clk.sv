// #418: div is under v/y_z, u_x/y_z and u_x_y/z; the real v_1 has none.
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, d, output logic q);
  dleaf y_z (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module mid2(input logic ca, cb, d, output logic q);
  dleaf z (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module plain (input logic d); endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  mid u_x (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  mid2 u_x_y (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  plain v_1 (.d(d[0]));
  mid v (.ca(ca), .cb(cb), .d(d[0]), .q());
endmodule
