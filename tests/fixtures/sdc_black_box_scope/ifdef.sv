// a is declared once in each `ifdef branch: one net, whichever is built.
module top(input logic ca, cb, d, output logic q, y);
`ifdef KEEP
  (* keep *) logic a;
`else
  logic a;
`endif
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) q <= a;
  bbcell u_bb (.A(a), .Y(y));
endmodule
