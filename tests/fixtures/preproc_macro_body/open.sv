module sub(input logic a);
endmodule
// The macro opens the conditional; the source goes on with it and closes it.
`define WHEN(T) `ifdef T
module top(input logic a);
  `WHEN(A) sub w (.a(a));
`else
  sub u (.a(a));
`endif
  sub v (.a(a));
endmodule
