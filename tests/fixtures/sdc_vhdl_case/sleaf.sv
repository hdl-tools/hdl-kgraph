// An SV leaf with a mixed-case net: Nq launched on ca, read on cb.
module sleaf (input logic ca, cb, d, output logic q);
  logic Nq;
  always_ff @(posedge ca) Nq <= d;
  always_ff @(posedge cb) q <= Nq;
endmodule
