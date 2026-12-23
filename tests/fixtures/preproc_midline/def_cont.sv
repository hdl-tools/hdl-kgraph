module sub(input logic a);
endmodule
module top(input logic a); `define USE_W \
  1
`ifdef USE_W
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule
