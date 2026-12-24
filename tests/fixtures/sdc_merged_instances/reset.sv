// #516: x_q resets u's flop, y_q v's.
module dst(input logic cb, r, d, output logic q);
  always_ff @(posedge cb or posedge r) if (r) q <= 1'b0; else q <= d;
endmodule

module top(input logic ca, cb, d1, d2, d, output logic q1, q2);
  logic x_q, y_q;
  always_ff @(posedge ca) x_q <= d1;
  always_ff @(posedge ca) y_q <= d2;
  dst u (.cb(cb), .r(x_q), .d(d), .q(q1));
  dst v (.cb(cb), .r(y_q), .d(d), .q(q2));
endmodule
