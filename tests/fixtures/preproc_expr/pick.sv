// The issue's reproducer; the tests put other conditions in place of this one.
module sub(input logic a);
endmodule
module top(input logic a);
`ifdef (A && B)
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule
