// #583: x_o and y_o reset the two copies.
module dst(input logic cb, r, d, output logic q);
  always_ff @(posedge cb or posedge r) if (r) q <= 0; else q <= d;
endmodule

module top(input logic ca, cb, d1, d2, e, output logic x_o, y_o, q1, q2);
  always_ff @(posedge ca) x_o <= d1;
  always_ff @(posedge ca) y_o <= d2;
  dst u (.cb(cb), .r(x_o), .d(e), .q(q1));
  dst v (.cb(cb), .r(y_o), .d(e), .q(q2));
endmodule
