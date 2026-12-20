// #324: the reset r is launched on ca and resets the flops that drive the
// output ports qb (on cb) and qc (on cc).
module rtop(input logic ca, cb, cc, d, output logic qb, qc);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb or posedge r) if (r) qb <= 1'b0; else qb <= d;
  always_ff @(posedge cc or posedge r) if (r) qc <= 1'b0; else qc <= d;
endmodule
