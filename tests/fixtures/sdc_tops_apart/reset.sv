// #584: x_q and y_q are the resets.
module dst(input logic cb, r, d, output logic q);
  always_ff @(posedge cb or posedge r) if (r) q <= 0; else q <= d;
endmodule

module top1(input logic ca, cb, d, e, output logic q);
  logic x_q;
  always_ff @(posedge ca) x_q <= d;
  dst u (.cb(cb), .r(x_q), .d(e), .q(q));
endmodule

module top2(input logic ca, cb, d, e, output logic q);
  logic y_q;
  always_ff @(posedge ca) y_q <= d;
  dst v (.cb(cb), .r(y_q), .d(e), .q(q));
endmodule
