module sub(input logic a);
endmodule
`define PICK(T, p) `ifdef T sub w (.a(p)); `else sub u (.a(p)); `endif
module top(input logic a);
  `PICK(A, a) sub v (.a(a));
endmodule
