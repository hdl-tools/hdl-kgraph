// Included by a.sv in a branch that a compile without defines skips, and by b.sv and
// c.sv in the code that it reads (#537).
`ifndef X_SVH
`define X_SVH
module x(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
`endif
