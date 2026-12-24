// #474: the loop g beside a block g0.
// a_q -> q (through m) is an unsynchronized ca -> cb crossing; sel ties it off.
module leaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, d, s);
  for (genvar i = 0; i < 2; i++) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d), .s(s), .q());
  end
  if (1) begin : g0
    leaf u (.ca(ca), .cb(cb), .d(d), .s(s), .q());
  end
endmodule
