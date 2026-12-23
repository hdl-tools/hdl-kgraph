module sub(input logic a);
endmodule
module top(input logic a);
`define USE_W 1 /* opens after a directive:
`undef USE_W
*/
`ifdef USE_W /* and
`else
*/ sub w (.a(a));
`else
  sub u (.a(a));
`endif /* and
`ifdef A */
  sub v (.a(a));
endmodule
