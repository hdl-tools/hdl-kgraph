// #522: q (ca) of u resets y (cb) past the pin u/q and an inverter.
module src(input logic ca, d, output logic q);
  always_ff @(posedge ca) q <= d;
endmodule

module top(input logic ca, cb, i, output logic y);
  logic m, r;
  src u (.ca(ca), .d(i), .q(m));
  assign r = ~m;
  always_ff @(posedge cb or posedge r) if (r) y <= 1'b0; else y <= i;
endmodule
