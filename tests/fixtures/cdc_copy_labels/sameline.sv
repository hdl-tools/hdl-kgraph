// #420: three alternatives of the instance u on one source line, and v beside them.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, d, output logic q0, q1);
  leaf v (.ca(ca), .cb(cb), .d(d), .q(q1));
  `ifdef A leaf u (.ca, .cb, .d, .q(q0)); `elsif B leaf u (.ca, .cb, .d, .q(q0)); `else leaf u (.ca, .cb, .d, .q(q0)); `endif
endmodule
