// #316 with #262/#279: hleaf's s_q is launched on ca in both instances;
// u0's crosses into qb (cb), u1's into qc (cc).
module hleaf(input logic clk, d, output logic q);
  logic s_q;
  always_ff @(posedge clk) s_q <= d;
  assign q = s_q;
endmodule

module htop(input logic ca, cb, cc, d, output logic qb, qc);
  logic x0, x1;
  hleaf u0(.clk(ca), .d(d), .q(x0));
  hleaf u1(.clk(ca), .d(d), .q(x1));
  always_ff @(posedge cb) qb <= x0;
  always_ff @(posedge cc) qc <= x1;
endmodule
