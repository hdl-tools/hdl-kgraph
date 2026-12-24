// #583: x_o and y_o, ports of top, are one net through dst.d.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top(input logic ca, cb, d1, d2, output logic x_o, y_o, q1, q2);
  always_ff @(posedge ca) x_o <= d1;
  always_ff @(posedge ca) y_o <= d2;
  dst u (.cb(cb), .d(x_o), .q(q1));
  dst v (.cb(cb), .d(y_o), .q(q2));
endmodule
