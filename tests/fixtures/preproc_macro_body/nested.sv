module sub(input logic a);
endmodule
`define PICK `ifdef A `INST(w) `else `INST(u) `endif
`define INST(n) sub n (.a(a));
`define BOTH `PICK `INST(v)
module top(input logic a);
  `BOTH
endmodule
