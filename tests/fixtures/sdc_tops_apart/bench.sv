// #584: top1 is a chip in a testbench; top2 tests dst alone.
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

module tb(input logic ca, cb, d, output logic q);
  logic s;
  always_ff @(posedge ca) s <= d;
  top1 c (.ca(ca), .cb(cb), .d(s), .q(q));
endmodule
