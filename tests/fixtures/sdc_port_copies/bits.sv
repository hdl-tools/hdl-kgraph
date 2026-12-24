// #583: x_o beside a bit of a bus, an inverted net, an array and a loop.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top(input logic ca, cb, d1, d2, input logic [1:0] e, output logic x_o, y, q1, q2, q3,
           output logic [1:0] b_o, q4, q5);
  always_ff @(posedge ca) x_o <= d1;
  always_ff @(posedge ca) y <= d2;
  always_ff @(posedge ca) b_o <= e;
  dst u (.cb(cb), .d(x_o), .q(q1));
  dst v (.cb(cb), .d(b_o[1]), .q(q2));
  dst n (.cb(cb), .d(~y), .q(q3));
  dst a[1:0] (.cb(cb), .d(b_o), .q(q4));
  for (genvar i = 0; i < 2; i++) begin : g
    dst w (.cb(cb), .d(b_o[i]), .q(q5[i]));
  end
endmodule
