// #401: no generate scope (u and v in top): u/... names top.u, as before.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  leaf v (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
endmodule
