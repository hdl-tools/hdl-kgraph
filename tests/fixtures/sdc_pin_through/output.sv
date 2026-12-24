// #515: q crosses to cb inside src, and in the parent past the pin u/q.
module src(input logic ca, cb, d, output logic q, r);
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) r <= q;
endmodule

module top(input logic ca, cb, d, output logic y, r);
  logic m;
  src u (.ca(ca), .cb(cb), .d(d), .q(m), .r(r));
  always_ff @(posedge cb) y <= m;
endmodule
