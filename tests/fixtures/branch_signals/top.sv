// The `ifdef branches connect another signal to one port of an instance (#640).
module cap (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module top (input logic ca, cb, d, output logic [5:0] q);
  logic a1_q, a2_q, b1_q, b2_q, n1, n2, y, z;
  always_ff @(posedge ca) a1_q <= d;
  always_ff @(posedge ca) a2_q <= d;
  always_ff @(posedge cb) b1_q <= d;
  always_ff @(posedge cb) b2_q <= d;

  cap u_name (.c(cb),
`ifdef X
    .d(b1_q),
`else
    .d(a1_q),
`endif
    .q(q[0]));

  cap u_place (cb,
`ifdef X
    a1_q,
`else
    a2_q,
`endif
    q[1]);

  cap u_out (ca, d,
`ifdef Y
    n1
`else
    n2
`endif
  );

  always_ff @(posedge ca) z <= a1_q;
  always_ff @(posedge cb) y <= n1 ^ n2;
endmodule
