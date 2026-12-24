// #516: u and v are in two tops, so x_q and y_q are never in one design.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top(input logic ca, cb, d1, output logic q1);
  logic x_q;
  always_ff @(posedge ca) x_q <= d1;
  dst u (.cb(cb), .d(x_q), .q(q1));
endmodule

module tb(input logic ca, cb, d2, output logic q2);
  logic y_q;
  always_ff @(posedge ca) y_q <= d2;
  dst v (.cb(cb), .d(y_q), .q(q2));
endmodule
