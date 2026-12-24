// #516: as base.sv, launched by two registers of top.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top(input logic ca, cb, d1, d2, output logic q1, q2);
  logic x_q, y_q;
  always_ff @(posedge ca) x_q <= d1;
  always_ff @(posedge ca) y_q <= d2;
  dst u (.cb(cb), .d(x_q), .q(q1));
  dst v (.cb(cb), .d(y_q), .q(q2));
endmodule
