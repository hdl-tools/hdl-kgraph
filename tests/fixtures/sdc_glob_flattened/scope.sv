// #418: real instances inside the generate blocks g and h.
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
module top (input logic ca, cb, d0, output logic q0, q1, q2, q3);
  if (1) begin : g
    mid u_x (.ca(ca), .cb(cb), .d(d0), .q(q0));
    leaf_b u_x_y (.ca(ca), .cb(cb), .d(d0), .q(q1));
  end
  if (1) begin : h
    leaf_c u_h (.ca(ca), .cb(cb), .d(d0), .q(q2));
  end
  leaf_b u_i (.ca(ca), .cb(cb), .d(d0), .q(q3));
endmodule
