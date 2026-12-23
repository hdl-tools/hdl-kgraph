module sub(input logic a);
endmodule
module top(input logic a);
`undef USE_W sub v (.a(a));
`ifdef USE_W
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule
