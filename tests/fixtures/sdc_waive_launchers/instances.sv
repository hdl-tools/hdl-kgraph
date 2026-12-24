// #517: the two registers are s_q in two instances of one module.
module src(input logic ca, d, output logic s_q);
  always_ff @(posedge ca) s_q <= d;
endmodule

module top(input logic ca, cb, d1, d2, output logic q);
  logic a, b, m;
  src u1 (.ca(ca), .d(d1), .s_q(a));
  src u2 (.ca(ca), .d(d2), .s_q(b));
  assign m = a ^ b;
  always_ff @(posedge cb) q <= m;
endmodule
