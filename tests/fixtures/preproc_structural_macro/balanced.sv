// #442: a macro that stands for a whole module opens and closes it.
`define STUB_MODULE(name) module name(input logic a); \
  logic b; \
endmodule
`ifdef TB_STUB
`STUB_MODULE(stub)
`endif
module top(input logic ca, cb, d, output logic q);
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
