// #412: the instance leaf (of mid, holding a flop s) is called as the unit of
// the instance s_reg, so leaf:s_reg reads as Quartus's entity:instance too.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, d, output logic s);
  logic a;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic q, r);
  mid leaf (.ca(ca), .cb(cb), .d(d[0]), .s(r));
  leaf s_reg (.ca(ca), .cb(cb), .d(d[1]), .q(q));
endmodule
