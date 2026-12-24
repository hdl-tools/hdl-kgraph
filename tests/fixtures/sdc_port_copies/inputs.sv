// #583: d1 is an input port that nothing in the design drives.
module dst(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top(input logic ca, cb, d1, d2, output logic q1, q2);
  logic y;
  always_ff @(posedge ca) y <= d2;
  dst u (.cb(cb), .d(d1), .q(q1));
  dst v (.cb(cb), .d(y), .q(q2));
endmodule
