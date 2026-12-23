module sub(input logic a);
endmodule
module top(input logic a);
/* c */ `define USE_W
`ifdef USE_W
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule
