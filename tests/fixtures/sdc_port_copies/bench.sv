// #583: x_i and y_i, ports of a chip in a testbench, are one net through dst.d.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module chip(input logic cb, x_i, y_i, output logic q1, q2);
  dst u (.cb(cb), .d(x_i), .q(q1));
  dst v (.cb(cb), .d(y_i), .q(q2));
endmodule

module tb(input logic ca, cb, d1, d2);
  logic xt, yt, q1, q2;
  always_ff @(posedge ca) xt <= d1;
  always_ff @(posedge ca) yt <= d2;
  chip c (.cb(cb), .x_i(xt), .y_i(yt), .q1(q1), .q2(q2));
endmodule
