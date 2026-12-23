// #440: the two GATES conditionals open and close a module, so they belong
// together and parse; only the stub gives way.
`ifdef GATES
module wrapper;
`endif
module inner(input logic a);
endmodule
`ifdef GATES
endmodule
`endif

module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
endmodule
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
