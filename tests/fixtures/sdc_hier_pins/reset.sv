// #391: r (launched on ca) resets q_reg (cb) inside u, which drives the
// output port q: a reset-domain crossing into the flop behind u/q.
module rleaf(input logic cb, r, d, output logic q);
  always_ff @(posedge cb or posedge r) if (r) q <= 1'b0; else q <= d;
endmodule

module top(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
  rleaf u (.cb(cb), .r(r), .d(d), .q(q));
endmodule
