// #415: a tied select sel, a divider div and their register cells' names on
// two instances of the generate block g.
module aux(input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule
module top(input logic ca, cb, d, s, output logic q, r, x, y);
  logic a_q, sel, m, div, d_q, s1;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) d_q <= d;
  always_ff @(posedge cb) begin s1 <= d_q; r <= s1; end
  if (1) begin : g
    aux sel_reg (.c(ca), .d(d), .q(x));
    aux div_reg (.c(ca), .d(d), .q(y));
  end
endmodule
