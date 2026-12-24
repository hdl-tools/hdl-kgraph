// #522: o_q (ca) in u drives the bus, which top captures (cb) past an
// inverter: the path leaves u by the inout pin.
module pad(input logic ca, i, inout wire d);
  logic o_q;
  always_ff @(posedge ca) o_q <= i;
  assign d = ~o_q;
endmodule

module top(input logic ca, cb, i, output logic q0);
  wire bus;
  logic t;
  pad u (.ca(ca), .i(i), .d(bus));
  assign t = ~bus;
  always_ff @(posedge cb) q0 <= t;
endmodule
