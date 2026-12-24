// #584: the nets are output ports.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top1(input logic ca, cb, d, output logic q, x_o);
  always_ff @(posedge ca) x_o <= d;
  dst u (.cb(cb), .d(x_o), .q(q));
endmodule

module top2(input logic ca, cb, d, output logic q, y_o);
  always_ff @(posedge ca) y_o <= d;
  dst v (.cb(cb), .d(y_o), .q(q));
endmodule
