// #442: a macro with arguments whose text pastes `endmodule` together. The use
// names `module`, which the scan of the source text took for an opener.
`define CLOSE(kw, name) end``kw : name
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB
  assign q = d;
`CLOSE(module, top)
`else
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
`endif
