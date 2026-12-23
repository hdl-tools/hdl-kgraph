// Comments in the expression, one of them with a parenthesis, and behind it.
module sub(input logic a);
endmodule
module top(input logic a);
`ifdef /* both */ (A /* ) */ &&B) /* on */ // (
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule
