module sub(input logic a);
endmodule
`define SET(N) `undef N `define N
`define CLEAR(N) `undef N
module top(input logic a);
  `SET(A)
`ifdef A
  sub w (.a(a));
`else
  sub u (.a(a));
`endif
  `CLEAR(B) sub v (.a(a));
`ifdef B
  sub x (.a(a));
`endif
endmodule
