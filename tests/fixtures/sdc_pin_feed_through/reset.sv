// #518: a_q (ca) reaches the asynchronous reset of y (cb) through u.
module pass(input logic d, output logic q);
  assign q = ~d;
endmodule

module top(input logic ca, cb, d, output logic y);
  logic a_q, m, r;
  always_ff @(posedge ca) a_q <= d;
  pass u (.d(a_q), .q(m));
  assign r = ~m;
  always_ff @(posedge cb or posedge r) if (r) y <= 1'b0; else y <= d;
endmodule
