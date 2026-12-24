// #583: as outs.sv, with dst two levels down, x_o in two of the three copies.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module mid(input logic cb, d, output logic q);
  dst i (.cb(cb), .d(d), .q(q));
endmodule

module top(input logic ca, cb, d1, d2, output logic x_o, y_o, q1, q2, q3);
  always_ff @(posedge ca) x_o <= d1;
  always_ff @(posedge ca) y_o <= d2;
  mid u (.cb(cb), .d(x_o), .q(q1));
  mid v (.cb(cb), .d(y_o), .q(q2));
  mid w (.cb(cb), .d(x_o), .q(q3));
endmodule
