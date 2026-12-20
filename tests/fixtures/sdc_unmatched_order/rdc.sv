// #322: the reset r, launched on ca, resets on cb a process that drives qb
// and qb2 (a reset-domain crossing), so -to qb cannot be decided; d2 is the
// object of a generated clock whose master is not known.
module rtop(input logic ca, cb, d, d2, output logic qb, qb2, qg);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb or posedge r)
    if (r) begin qb <= 1'b0; qb2 <= 1'b0; end else begin qb <= d; qb2 <= d; end
  always_ff @(posedge ca) qg <= d2;
endmodule
