// #418: the real u_x_y and s_p hold no n. {u_x_*/n} reads as two flattened
// names (u_x/y_z, u_x/w), {s_*/n} as the elements of s/v and the iterations
// of s/g.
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
module mid (input logic ca, cb, d, output logic [1:0] q);
  leaf_a y_z (.ca(ca), .cb(cb), .d(d), .q(q[0]));
  leaf_c w (.ca(ca), .cb(cb), .d(d), .q(q[1]));
endmodule
module arr (input logic ca, cb, d, output logic [1:0] q, output logic [1:0] r);
  leaf_a v [1:0] (.ca(ca), .cb(cb), .d(d), .q(q));
  for (genvar i = 0; i < 2; i++) begin : g
    leaf_c t (.ca(ca), .cb(cb), .d(d), .q(r[i]));
  end
endmodule
module top (input logic ca, cb, d0, output logic [1:0] q0, output logic q1, q2, output logic [1:0] q3, q4);
  mid u_x (.ca(ca), .cb(cb), .d(d0), .q(q0));
  leaf_b u_x_y (.ca(ca), .cb(cb), .d(d0), .q(q1));
  arr s (.ca(ca), .cb(cb), .d(d0), .q(q3), .r(q4));
  leaf_b s_p (.ca(ca), .cb(cb), .d(d0), .q(q2));
endmodule
