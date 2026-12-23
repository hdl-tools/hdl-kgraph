// #417: a flop-divided clock on a folded net (p1_div), its -source and a
// folded mux select (p1_sel); p2 is the other copy of each.
module dleaf(input logic ca, cb, d, s, output logic q, output logic div);
  logic a_q, sel;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  always_ff @(posedge cb) q <= sel ? a_q : 1'b0;
endmodule
module top(input logic ca, cb, input logic [1:0] d, s, output logic [1:0] q, o);
  dleaf p1 (.ca(ca), .cb(cb), .d(d[0]), .s(s[0]), .q(q[0]), .div(o[0]));
  dleaf p2 (.ca(ca), .cb(cb), .d(d[1]), .s(s[1]), .q(q[1]), .div(o[1]));
endmodule
