// #584: as below.sv, with top1 a chip in a testbench.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module mid(input logic cb, d, output logic q);
  dst i (.cb(cb), .d(d), .q(q));
endmodule

module top1(input logic ca, cb, d, output logic q);
  logic x_q;
  always_ff @(posedge ca) x_q <= d;
  mid u (.cb(cb), .d(x_q), .q(q));
endmodule

module top2(input logic ca, cb, d, output logic q);
  logic y_q;
  always_ff @(posedge ca) y_q <= d;
  dst v (.cb(cb), .d(y_q), .q(q));
endmodule

module tb(input logic ca, cb, d, output logic q);
  top1 c (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
