// The expression stands in a macro's text and takes its names from arguments.
module sub(input logic a);
endmodule
`define PICK(X, Y) `ifdef (X && \
    Y) sub w (.a(a)); `else sub u (.a(a)); `endif
module top(input logic a);
  `PICK(A, B) sub v (.a(a));
endmodule
