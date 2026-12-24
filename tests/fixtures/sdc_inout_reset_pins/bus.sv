// #522: a pad drives its own bus from o_q (ca) and reads it back (cb): that
// path passes no pin. x_q (ca) drives the bus from outside.
module pad(input logic ca, cb, oe, i, inout wire d, output logic q);
  logic o_q, t;
  always_ff @(posedge ca) o_q <= i;
  assign d = oe ? o_q : 1'bz;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, oe, i, j, output logic q0);
  wire bus;
  logic x_q;
  always_ff @(posedge ca) x_q <= j;
  assign bus = oe ? 1'bz : x_q;
  pad u (.ca(ca), .cb(cb), .oe(oe), .i(i), .d(bus), .q(q0));
endmodule
