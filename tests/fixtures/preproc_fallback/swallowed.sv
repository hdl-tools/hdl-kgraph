// #441: `;` is missing after the header of `other`. Behind the stub branch, the
// parser gives up from `top`'s second `endmodule` up to there, so the
// both-branches error starts on another line but covers that one.
module top(input logic ca, cb, d, output logic q);
`ifdef TB_STUB assign q = d; endmodule `else leaf u (.ca(ca), .cb(cb), .d(d), .q(q)); endmodule `endif

module other(input logic ca, cb, d, output logic q)
  leaf v (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
