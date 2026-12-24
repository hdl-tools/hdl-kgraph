// One buffer module drives the clock `k` in one instance and carries data in
// another, which has no plain net on a port (#658): `a_q` crosses from ca to k
// in `v[0]`. The tests replace single lines.
module bf(input logic i, output logic o);
  assign o = i;
endmodule

module top(input logic ca, cb, d, e, output logic q);
  logic a_q, k, x;
  logic [1:0] v;
  always_ff @(posedge ca) a_q <= d;
  bf u1(.i(cb), .o(k));
  bf u2(.i(a_q & e), .o(v[0]));
  always_ff @(posedge k) q <= v[0];
endmodule
