// #477: an instance u in both copies of mid, on different clock pairs.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, d, output logic q);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, cc, cd, input logic [1:0] d, output logic [1:0] q);
  mid x (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  mid y (.ca(cc), .cb(cd), .d(d[1]), .q(q[1]));
endmodule
