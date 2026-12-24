// #579: a connection of one `ifdef branch stands in the place of that of another.
module cap (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module top (input logic ca, cb, d, e, output logic q);
  logic a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) b_q <= e;
  cap u (cb,
`ifdef X
         a_q,
`else
         b_q,
`endif
         q);
endmodule
