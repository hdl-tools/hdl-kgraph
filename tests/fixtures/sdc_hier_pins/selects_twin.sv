// #429: selects.sv's bit selects of two ports of u bound to one net.
module sync(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module mid(input logic cb, input logic [1:0] d, e, output logic [1:0] q);
  sync s0 (.cb(cb), .d(d[0]), .q(q[0]));
  sync s1 (.cb(cb), .d(e[1]), .q(q[1]));
endmodule

module top(input logic ca, cb, input logic [1:0] di, output logic [1:0] q0);
  logic [1:0] x;
  always_ff @(posedge ca) x <= di;
  mid u (.cb(cb), .d(x), .e(x), .q(q0));
endmodule
