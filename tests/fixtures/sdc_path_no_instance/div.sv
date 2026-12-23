// #424: dleaf divides ca into div and launches a_q on it into cb; two
// copies p1 and p2, no instance nosuch.
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  dleaf p1 (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  dleaf p2 (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
endmodule
