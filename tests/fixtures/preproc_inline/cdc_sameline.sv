// #422 / #420: three alternatives of one instance u on the module header line.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q); `ifdef ALT leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0])); `elsif ALT2 leaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1])); `else leaf u (.ca(ca), .cb(cb), .d(d[2]), .q(q[2])); `endif
  leaf v (.ca(ca), .cb(cb), .d(d[3]), .q(q[3]));
endmodule
