// #427: an instance array m [1:0] of mid, each holding an instance v of
// leaf: m/v/... names no element, {m[*]/v/...} every one.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module mid(input logic ca, cb, d, output logic q);
  leaf v (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  mid m [1:0] (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
