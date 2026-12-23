// #429: an output pin past which the flop reads a bit select of its net.
module sync(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module src(input logic ca, input logic [1:0] d, output logic [1:0] q);
  always_ff @(posedge ca) q <= d;
endmodule

module top(input logic ca, cb, input logic [1:0] di, output logic q0);
  logic [1:0] x;
  src u (.ca(ca), .d(di), .q(x));
  sync p (.cb(cb), .d(x[0]), .q(q0));
endmodule
