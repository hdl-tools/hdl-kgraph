// #408 with #422's one-line conditional: the stub branch on one line.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB assign q = d; endmodule `else leaf u (.ca(ca), .cb(cb), .d(d), .q(q)); endmodule `endif
