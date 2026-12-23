// #403: set_case_analysis on a register's output pin (p1/sel_reg/Q). Each
// cleaf's crossing a_q -> q passes a mux whose select is the flop sel; p2
// runs on other clocks (cc -> cd), so the rows tell the copies apart.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, cc, cd, input logic [1:0] d, s, output logic [1:0] q);
  cleaf p1 (.ca(ca), .cb(cb), .d(d[0]), .s(s[0]), .q(q[0]));
  cleaf p2 (.ca(cc), .cb(cd), .d(d[1]), .s(s[1]), .q(q[1]));
endmodule
