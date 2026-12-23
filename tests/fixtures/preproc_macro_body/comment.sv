module sub(input logic a);
endmodule
// A macro named behind // or in a block comment is not read.
`define PICK sub u (.a(a)); \
  `ifdef A sub w (.a(a)); `endif `define B
module top(input logic a);
  // `PICK
  /* `PICK */
  sub v (.a(a)); // see `PICK
`ifdef B
  sub x (.a(a));
`endif
endmodule
