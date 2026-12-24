// #522: a_q (ca) resets q (cb) past the pin u/rn and an inverter, and u's data
// d past another.
module rcap(input logic cb, rn, d, output logic q);
  logic r, t;
  assign r = ~rn;
  assign t = ~d;
  always_ff @(posedge cb or posedge r) if (r) q <= 1'b0; else q <= t;
endmodule

module top(input logic ca, cb, i, output logic q);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= i;
  always_ff @(posedge ca) b_q <= i;
  rcap u (.cb(cb), .rn(a_q), .d(b_q), .q(q));
endmodule
