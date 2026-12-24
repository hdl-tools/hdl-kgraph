// The array u1 beside an instance u10, whose name a glob reading of u1[0] fits.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  leaf u1 [1:0] (.ca(ca), .cb(cb), .d(d[1:0]), .q(q[1:0]));
  leaf u10 (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
