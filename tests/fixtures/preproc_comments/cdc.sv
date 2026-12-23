module leaf(input logic ca, input logic cb, input logic d, output logic q);
  logic s;
  always_ff @(posedge ca) s <= d;
  always_ff @(posedge cb) q <= s;
endmodule
module top(input logic ca, input logic cb, input logic d, output logic [1:0] q);
/* the stub, no longer used:
`ifdef STUB
  assign q = d;
endmodule
`else
*/
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q[0]));
  leaf v (.ca(ca), .cb(cb), .d(d), .q(q[1]));
endmodule
