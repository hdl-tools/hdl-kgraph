// #522: x_q (ca) reaches the bus from outside, and inside u by u/e as well.
module pad(input logic cb, e, inout wire d, output logic q);
  logic t;
  assign d = e ? 1'b0 : 1'bz;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, j, output logic q0);
  wire bus;
  logic x_q;
  always_ff @(posedge ca) x_q <= j;
  assign bus = ~x_q;
  pad u (.cb(cb), .e(x_q), .d(bus), .q(q0));
endmodule
