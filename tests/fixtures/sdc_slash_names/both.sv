// The hierarchy m/u1[0], and an instance whose own name is \m/u1[0].
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  leaf u1 [1:0] (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  mid m (.ca(ca), .cb(cb), .d(d[1:0]), .q(q[1:0]));
  leaf \m/u1[0] (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
endmodule
