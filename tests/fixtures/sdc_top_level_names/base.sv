// a_q, div and sel at the top level, in m1 and in m2.
module m1(input logic ca, cb, d, s, output logic q, dq);
  logic a_q, div, sel;
  assign sel = s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) dq <= sel & q;
  always_ff @(posedge cb) q <= a_q;
endmodule
module m2(input logic ca, cb, d, s, output logic q, dq);
  logic a_q, div, sel;
  assign sel = s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) dq <= sel & q;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, d, s, output logic q, dq, output logic [3:0] y);
  logic a_q, div, sel;
  assign sel = s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) dq <= sel & q;
  always_ff @(posedge cb) q <= a_q;
  m1 u (.ca(ca), .cb(cb), .d(d), .s(s), .q(y[0]), .dq(y[1]));
  m2 v (.ca(ca), .cb(cb), .d(d), .s(s), .q(y[2]), .dq(y[3]));
endmodule
