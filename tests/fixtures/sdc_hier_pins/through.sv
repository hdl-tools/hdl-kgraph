// #391: the crossing m -> y passes the pin u/q (the flop in src launches on
// ca, y_reg captures on cb): a through point, read as the net m.
module src(input logic ca, d, output logic q);
  always_ff @(posedge ca) q <= d;
endmodule

module top(input logic ca, cb, d, output logic y);
  logic m;
  src u (.ca(ca), .d(d), .q(m));
  always_ff @(posedge cb) y <= m;
endmodule
