// #515: r (ca) resets a cb flop in u and one in the parent, on a cc clock.
module rleaf(input logic cb, r, d, output logic q);
  always_ff @(posedge cb or posedge r) if (r) q <= 1'b0; else q <= d;
endmodule

module top(input logic ca, cb, cc, d, output logic q1, q2);
  logic r;
  always_ff @(posedge ca) r <= d;
  rleaf u (.cb(cb), .r(r), .d(d), .q(q1));
  always_ff @(posedge cc or posedge r) if (r) q2 <= 1'b0; else q2 <= d;
endmodule
