// A tie on what one instance of a module is connected to (#657): `b_q`, `c_q`
// and, behind `w`, `s_q` cross from ca to cb through other instances of the
// same modules. The tests replace single lines and choose the ties.
module bf(input logic i, output logic o);
  assign o = i;
endmodule

module mx(input logic a, input logic b, input logic s, output logic o);
  assign o = s ? a : b;
endmodule

module ff(input logic c, input logic d, input logic en, output logic q);
  always_ff @(posedge c) if (en) q <= d;
endmodule

module top(input logic ca, cb, d, e, sel, scan, output logic [5:0] q);
  logic a_q, b_q, c_q, s_q, w1, w2, m1, m2;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) b_q <= e;
  always_ff @(posedge ca) c_q <= d;
  always_ff @(posedge ca) s_q <= e;
  bf u1(.i(a_q), .o(w1));
  bf u2(.i(b_q), .o(w2));
  always_ff @(posedge cb) q[0] <= w1;
  always_ff @(posedge cb) q[1] <= w2;
  mx x1(.a(c_q), .b(e), .s(scan), .o(m1));
  mx x2(.a(c_q), .b(e), .s(sel), .o(m2));
  always_ff @(posedge cb) q[2] <= m1;
  always_ff @(posedge cb) q[3] <= m2;
  ff v(.c(cb), .d(s_q), .en(e), .q(q[4]));
  ff w(.c(cb), .d(s_q), .en(e), .q(q[5]));
endmodule
