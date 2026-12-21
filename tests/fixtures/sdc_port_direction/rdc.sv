// #342: the reset launcher r_reg drives the output port r, which resets the
// flop qb_reg on cb (a reset-domain crossing ca -> cb).
module rtop(input logic ca, cb, d, output logic r, qb);
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb or posedge r) if (r) qb <= 1'b0; else qb <= d;
endmodule
