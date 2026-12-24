// #522: a pad drives its own bus from o_q (ca) and reads it back (cb): that
// path passes no pin.
module pad(input logic ca, cb, oe, i, inout wire d, output logic q);
  logic o_q, t;
  always_ff @(posedge ca) o_q <= i;
  assign d = oe ? o_q : 1'bz;
  assign t = ~d;
  always_ff @(posedge cb) q <= t;
endmodule

module top(input logic ca, cb, oe, i, output logic q0);
  wire bus;
  pad u (.ca(ca), .cb(cb), .oe(oe), .i(i), .d(bus), .q(q0));
endmodule
