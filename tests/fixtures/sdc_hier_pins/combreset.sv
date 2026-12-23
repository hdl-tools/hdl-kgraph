// #429: r (ca) resets q_reg (cb) in u past the pin u/r and an inverter.
module rleaf(input logic cb, r, d, output logic q);
  logic rn;
  assign rn = ~r;
  always_ff @(posedge cb or negedge rn) if (!rn) q <= 1'b0; else q <= d;
endmodule

module top(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
  rleaf u (.cb(cb), .r(r), .d(d), .q(q));
endmodule
