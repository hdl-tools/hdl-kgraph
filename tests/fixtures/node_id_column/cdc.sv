// Unsynchronized crossings in instances that share a line and a name: three
// alternatives, and three uses of one macro of the header.
`include "cdc.svh"
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, input logic [6:0] d, output logic [6:0] q);
  `ifdef A leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0])); `elsif B leaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1])); `else leaf u (.ca(ca), .cb(cb), .d(d[2]), .q(q[2])); `endif
  `LEAF(3) `LEAF(4) `LEAF(5)
endmodule
