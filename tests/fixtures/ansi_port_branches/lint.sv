module m(input logic a,
`ifdef DBG
  output logic dbg,
`endif
  b, output logic q);
  assign q = a & b;
endmodule
module top(input logic x, output logic y);
  m u(.a(x), .b(x), .q(y));
endmodule
