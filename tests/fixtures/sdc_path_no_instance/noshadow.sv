// #424: top's own flop s, and a generate block g holding leaf u: g holds
// no register s, so g/s_reg names nothing.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, d, output logic q, s);
  if (1) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
  end
  always_ff @(posedge cb) s <= d;
endmodule
