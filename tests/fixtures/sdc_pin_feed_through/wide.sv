// #518: seven crossings behind one pin, and an array of feed-throughs.
module pass(input logic d, output logic q);
  assign q = ~d;
endmodule

module top(input logic ca, cb, d, output logic [6:0] y, output logic [1:0] z);
  logic a_q, m, w0, w1, w2, w3, w4, w5, w6;
  logic [1:0] b_q, n, x;
  always_ff @(posedge ca) a_q <= d;
  pass u (.d(a_q), .q(m));
  assign w0 = ~m;
  assign w1 = ~m;
  assign w2 = ~m;
  assign w3 = ~m;
  assign w4 = ~m;
  assign w5 = ~m;
  assign w6 = ~m;
  always_ff @(posedge cb) y[0] <= w0;
  always_ff @(posedge cb) y[1] <= w1;
  always_ff @(posedge cb) y[2] <= w2;
  always_ff @(posedge cb) y[3] <= w3;
  always_ff @(posedge cb) y[4] <= w4;
  always_ff @(posedge cb) y[5] <= w5;
  always_ff @(posedge cb) y[6] <= w6;
  always_ff @(posedge ca) b_q <= {d, d};
  pass a [1:0] (.d(b_q), .q(n));
  assign x = ~n;
  always_ff @(posedge cb) z <= x;
endmodule
