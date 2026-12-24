// #518: a_q (ca) reaches y (cb) straight through u, captured on the net of u/q.
module pass(input logic d, output logic q);
  assign q = ~d;
endmodule

module top(input logic ca, cb, d, output logic y);
  logic a_q, m, w;
  always_ff @(posedge ca) a_q <= d;
  pass u (.d(a_q), .q(m));
  assign w = m ^ d;
  always_ff @(posedge cb) y <= m;
endmodule
