// An SV-only design: names stay case-sensitive (#423).
module svtop (input logic ca, cb, d0, d1, output logic q0, q1);
  sleaf u_x (.ca(ca), .cb(cb), .d(d0), .q(q0));
  sleaf u_w (.ca(ca), .cb(cb), .d(d1), .q(q1));
endmodule
