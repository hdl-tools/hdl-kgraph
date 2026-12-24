// #647: the bench unit_tb has a p of its own; chip, in chip_tb, has the p meant.
module leaf(input logic ca, cb, d, output logic q);
  logic dv, r;
  always_ff @(posedge ca) dv <= ~dv;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) q <= r;
  CELL u_bb (.A(r));
endmodule
module chip(input logic ca, cb, d);
  leaf p (.ca(ca), .cb(cb), .d(d), .q());
endmodule
module chip_tb(input logic ca, cb, d);
  chip u (.ca(ca), .cb(cb), .d(d));
endmodule
module unit_tb(input logic ca, cb, d);
  leaf p (.ca(ca), .cb(cb), .d(d), .q());
endmodule
