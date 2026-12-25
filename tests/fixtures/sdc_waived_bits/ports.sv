// #722: two instances of one module behind the bits of one vector.
module leaf(input logic k, d, output logic q);
  logic a;
  always_ff @(posedge k) a <= d;
  assign q = a;
endmodule
module top(input logic ca, cb, d, e, output logic z, y);
  logic [1:0] w;
  leaf u0(.k(cb), .d(d), .q(w[0]));
  leaf u1(.k(cb), .d(e), .q(w[1]));
  always_ff @(posedge ca) z <= w[1];
  always_ff @(posedge ca) y <= ^w;
endmodule
