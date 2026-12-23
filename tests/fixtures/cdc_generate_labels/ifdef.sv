// #393: two `ifdef alternatives of one instance u (no generate scope): told
// apart by source line, as their node ids are (top.u, top.u@<line>).
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
`ifdef ALT
  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
`else
  leaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
`endif
  leaf v (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
endmodule
