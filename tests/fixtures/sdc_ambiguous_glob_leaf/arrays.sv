// #477: an instance array u in each of two modules.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module m1(input logic ca, cb, d, output logic q);
  logic [1:0] w; assign q = w[0]; leaf u [1:0] (.ca(ca), .cb(cb), .d(d), .q(w));
endmodule
module m2(input logic ca, cb, d, output logic q);
  logic [1:0] w; assign q = w[0]; leaf u [1:0] (.ca(ca), .cb(cb), .d(d), .q(w));
endmodule
module top(input logic ca, cb, cc, cd, input logic [1:0] d, output logic [1:0] q);
  m1 x (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  m2 y (.ca(cc), .cb(cd), .d(d[1]), .q(q[1]));
endmodule
