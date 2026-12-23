module sub(input logic a);
endmodule
`define BODY `ifdef B `else `include "body.svh" `endif
module top(input logic a);
  `BODY sub v (.a(a));
endmodule
