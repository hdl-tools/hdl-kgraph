// #442: stub.sv with a real syntax error (#441) in another module.
`define END_STUB endmodule
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
`END_STUB
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
module other(input logic a);
  assign = ;
endmodule
