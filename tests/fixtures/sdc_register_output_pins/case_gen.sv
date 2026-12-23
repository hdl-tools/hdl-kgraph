// #403: case.sv's leaf as top.u and as g.u in a generate block (#394, #401),
// g.u on other clocks: u/sel_reg/Q names top.u alone, g/u/sel_reg/Q g.u.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, cc, cd, input logic [1:0] d, s, output logic [1:0] q);
  cleaf u (.ca(ca), .cb(cb), .d(d[0]), .s(s[0]), .q(q[0]));
  if (1) begin : g
    cleaf u (.ca(cc), .cb(cd), .d(d[1]), .s(s[1]), .q(q[1]));
  end
endmodule
