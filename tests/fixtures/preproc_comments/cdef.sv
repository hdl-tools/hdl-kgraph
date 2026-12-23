module sub(input logic a);
endmodule
/* example:
`define USE_W
*/
module top(input logic a);
`ifdef USE_W
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
endmodule
