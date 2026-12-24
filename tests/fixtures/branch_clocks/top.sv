// The `ifdef branches connect another clock, and another asynchronous reset, to
// one port of an instance (#639).
module cap (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module rcap (input logic c, r, d, output logic q);
  always_ff @(posedge c or negedge r)
    if (!r) q <= 1'b0;
    else q <= d;
endmodule

module mid (input logic c, d, output logic q);
  cap u_cap (.c(c), .d(d), .q(q));
endmodule

module ckbuf (input logic i, output logic o);
  assign o = i;
endmodule

module top (input logic ca, cb, cc, d, output logic [5:0] q);
  logic b_q, ra, rb, k;
  always_ff @(posedge cb) b_q <= d;
  always_ff @(posedge ca) ra <= d;
  always_ff @(posedge cb) rb <= d;

  cap u_name (
`ifdef X
    .c(ca),
`else
    .c(cb),
`endif
    .d(b_q), .q(q[0]));

  cap u_place (
`ifdef X
    ca,
`elsif Y
    cc,
`else
    cb,
`endif
    b_q, q[1]);

  mid u_mid (
`ifdef X
    .c(ca),
`else
    .c(cb),
`endif
    .d(b_q), .q(q[2]));

  ckbuf u_buf (
`ifdef X
    ca,
`else
    cb,
`endif
    k);
  cap u_after (.c(k), .d(b_q), .q(q[3]));

  rcap u_reset (
    cc,
`ifdef X
    ra,
`else
    rb,
`endif
    d, q[4]);
endmodule
