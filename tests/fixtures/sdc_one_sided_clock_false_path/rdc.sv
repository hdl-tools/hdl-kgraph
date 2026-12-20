// #315: the reset ra is launched on ca and resets flops on cb; rb is
// launched on cb and resets a flop on ca (two reset-domain crossings, one
// per direction).
module rtop(input logic ca, cb, d, output logic qb, qa);
  logic ra, rb;
  always_ff @(posedge ca) ra <= d;
  always_ff @(posedge cb) rb <= d;
  always_ff @(posedge cb or posedge ra) if (ra) qb <= 1'b0; else qb <= d;
  always_ff @(posedge ca or posedge rb) if (rb) qa <= 1'b0; else qa <= d;
endmodule
