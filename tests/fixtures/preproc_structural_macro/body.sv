// #442: the macro's own text holds a conditional (#433), and each of its
// branches closes the module through another macro.
`define END_STUB endmodule
`define FINISH `ifdef LABELS `END_STUB : top `else `END_STUB `endif
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
`FINISH
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
