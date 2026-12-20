// #314 with #262: pleaf runs on three clocks, so it is analysed per
// instance; xa (u_a, ca) crosses into u_b (cb) and u_c (cc).
module pleaf(input logic clk, d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module ptop(input logic ca, cb, cc, d, output logic qb, qc);
  logic xa;
  pleaf u_a(.clk(ca), .d(d), .q(xa));
  pleaf u_b(.clk(cb), .d(xa), .q(qb));
  pleaf u_c(.clk(cc), .d(xa), .q(qc));
endmodule
