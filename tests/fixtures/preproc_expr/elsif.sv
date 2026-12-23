module sub(input logic a);
endmodule
module top(input logic a);
`ifdef Z
  sub z (.a(a));
`elsif (A && B)
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule
