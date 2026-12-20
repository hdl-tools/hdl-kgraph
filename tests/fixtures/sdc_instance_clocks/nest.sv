// #279: a module made of clock-making modules, nested two ways. nmid holds
// two btop (u0, u1) and is instantiated once; npair holds one btop (u0) and
// is instantiated twice (p0, p1).
module nmid(input logic ca, cb, d, output logic [1:0] q);
  btop u0(.clk_in(ca), .d(d), .q(q[0]));
  btop u1(.clk_in(cb), .d(d), .q(q[1]));
endmodule

module npair(input logic c, d, output logic q);
  btop u0(.clk_in(c), .d(d), .q(q));
endmodule

module ntop(input logic ca, cb, d, output logic [3:0] q);
  nmid m0(.ca(ca), .cb(cb), .d(d), .q(q[1:0]));
  npair p0(.c(ca), .d(d), .q(q[2]));
  npair p1(.c(cb), .d(d), .q(q[3]));
endmodule
