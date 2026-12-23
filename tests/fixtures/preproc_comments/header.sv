module sub(input logic a);
endmodule
module top(input logic a);
`include "open.svh"
`ifdef USE_W
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
  sub v (.a(a));
endmodule
