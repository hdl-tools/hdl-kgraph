// #723: `a` and `ra` of m3 are on `ca`, `b` is on `cb`: only `u1.n1` crosses.
module m3 (input logic c0, c1, d, i0, i1, output logic ra);
  logic q0, q1, n0, n1;
  assign n0 = i0 & d;
  assign n1 = i1 & d;
  always_ff @(posedge c1) ra <= d;
  always_ff @(posedge c1) q0 <= n0;
  always_ff @(posedge c1) q1 <= n1;
endmodule

module m2 (input logic c0, c1, d, i0, output logic ra);
  logic o;
  always_ff @(posedge c0) ra <= d;
  m3 u2 (.c0(c0), .c1(c1), .d(d), .i0(i0), .i1(o), .ra(o));
endmodule

module top (input logic ca, cb, d);
  logic a, b;
  m2 u2 (.c0(cb), .c1(ca), .d(d), .i0(a), .ra(b));
  m3 u1 (.c0(cb), .c1(ca), .d(d), .i0(a), .i1(b), .ra(a));
endmodule
