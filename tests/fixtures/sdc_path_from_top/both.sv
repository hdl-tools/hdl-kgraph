// #647: the instances of mid y are those of top, by the same names and modules.
module leaf(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) q <= r;
  CELL u_bb (.A(r));
endmodule
module blk(input logic ca, cb, d);
  leaf u1 (.ca(ca), .cb(cb), .d(d), .q());
  leaf u2 (.ca(ca), .cb(cb), .d(d), .q());
endmodule
module mid(input logic ca, cb, d);
  leaf p (.ca(ca), .cb(cb), .d(d), .q());
  blk b (.ca(ca), .cb(cb), .d(d));
  leaf arr [1:0] (.ca(ca), .cb(cb), .d(d), .q());
  if (1) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d), .q());
  end
endmodule
module top(input logic ca, cb, d);
  leaf p (.ca(ca), .cb(cb), .d(d), .q());
  blk b (.ca(ca), .cb(cb), .d(d));
  leaf arr [1:0] (.ca(ca), .cb(cb), .d(d), .q());
  if (1) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d), .q());
  end
  mid y (.ca(ca), .cb(cb), .d(d));
endmodule
