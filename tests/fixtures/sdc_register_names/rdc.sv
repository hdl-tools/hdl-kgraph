// #316: the reset r is launched on ca and resets flops on cb and cc (two
// reset-domain crossings, also listed as CDC crossings).
module rtop(input logic ca, cb, cc, d, output logic qb, qc);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb or posedge r) if (r) qb <= 1'b0; else qb <= d;
  always_ff @(posedge cc or posedge r) if (r) qc <= 1'b0; else qc <= d;
endmodule
