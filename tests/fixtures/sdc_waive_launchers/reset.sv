// #517: r1_q and r2_q (ca) reset q (cb) through one OR.
module top(input logic ca, cb, d1, d2, d, output logic q);
  logic r1_q, r2_q, r;
  always_ff @(posedge ca) r1_q <= d1;
  always_ff @(posedge ca) r2_q <= d2;
  assign r = r1_q | r2_q;
  always_ff @(posedge cb or posedge r) if (r) q <= 1'b0; else q <= d;
endmodule
