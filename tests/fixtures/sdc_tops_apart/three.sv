// #584: a third top.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top1(input logic ca, cb, d, output logic q);
  logic x_q;
  always_ff @(posedge ca) x_q <= d;
  dst u (.cb(cb), .d(x_q), .q(q));
endmodule

module top2(input logic ca, cb, d, output logic q);
  logic y_q;
  always_ff @(posedge ca) y_q <= d;
  dst v (.cb(cb), .d(y_q), .q(q));
endmodule

module top3(input logic ca, cb, d, output logic q);
  logic z_q;
  always_ff @(posedge ca) z_q <= d;
  dst w (.cb(cb), .d(z_q), .q(q));
endmodule
