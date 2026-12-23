// #442: the stub branch closes the module through a macro.
`define END_STUB endmodule
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
`END_STUB
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
