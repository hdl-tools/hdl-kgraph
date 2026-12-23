// #412: the only instance of cleaf, whose registers p1:a_q_reg / p1:sel_reg:Q
// name one level down.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, d, s, output logic q);
  cleaf p1 (.ca(ca), .cb(cb), .d(d), .s(s), .q(q));
endmodule
