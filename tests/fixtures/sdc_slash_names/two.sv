// a/b/c is the instance c of \a/b, and the instance \a/b/c.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module sub(input logic ca, cb, d, output logic q);
  leaf c (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  sub \a/b (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  leaf \a/b/c (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  leaf v (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
endmodule
