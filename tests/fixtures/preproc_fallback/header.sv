// #408: two module headers, one per branch; the body and endmodule are shared.
`ifdef NARROW
module top(input logic ca, cb, output logic q);
  logic d;
  assign d = 1'b0;
`else
module top(input logic ca, cb, d, output logic q);
`endif
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
