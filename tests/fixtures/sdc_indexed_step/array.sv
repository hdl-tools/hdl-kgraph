// #474: the array u1 beside u10 and u15.
// a_q -> q (through m) is an unsynchronized ca -> cb crossing; sel ties it off.
module leaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, d, s);
  leaf u1 [1:0] (.ca(ca), .cb(cb), .d(d), .s(s), .q());
  leaf u10 (.ca(ca), .cb(cb), .d(d), .s(s), .q());
  leaf u15 (.ca(ca), .cb(cb), .d(d), .s(s), .q());
endmodule
