// #316: an exact match wins. The instance w_reg is a cell, so
// [get_cells w_reg] names it, not the flop w (ca, crossing into qb on cb).
module wleaf(input logic d, output logic q);
  assign q = d;
endmodule

module etop(input logic ca, cb, cc, d, output logic qb, qw);
  logic w;
  always_ff @(posedge ca) w <= d;
  always_ff @(posedge cb) qb <= w;
  wleaf w_reg(.d(d), .q(qw));
endmodule
