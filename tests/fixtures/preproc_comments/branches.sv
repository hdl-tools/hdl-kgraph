module sub(input logic a);
endmodule
module top(input logic a);
`ifdef A
  sub w (.a(a));
/* the old alternative:
`else
  sub q (.a(a));
`endif
`undef A
*/
`else
  sub u (.a(a));
`endif
/* closed here */ /* and
`ifndef A */ `ifdef A
  sub x (.a(a));
`endif
  sub v (.a(a));
endmodule
