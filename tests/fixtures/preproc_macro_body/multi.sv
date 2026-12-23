module sub(input logic a);
endmodule
// The macro text spans lines, and tests A where it is used, not defined.
`define PICK \
  `ifdef A \
    sub w (.a(a)); \
  `else \
    sub u (.a(a)); \
  `endif
`ifdef B
`define A
`endif
module top(input logic a);
  `PICK
  sub v (.a(a));
endmodule
