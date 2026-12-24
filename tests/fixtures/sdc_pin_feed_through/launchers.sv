// #518: near and far (ca) both reach y (cb), only far through u; near is the
// register the crossing on w is listed with. p also goes round u.
module pass(input logic d, output logic q);
  assign q = ~d;
endmodule

module top(input logic ca, cb, d, e, output logic y, z);
  logic near, far, p, m, n, w, x;
  always_ff @(posedge ca) near <= d;
  always_ff @(posedge ca) far <= e;
  always_ff @(posedge ca) p <= e;
  pass u (.d(far), .q(m));
  assign w = m ^ near;
  always_ff @(posedge cb) y <= w;
  pass v (.d(p), .q(n));
  assign x = n ^ p;
  always_ff @(posedge cb) z <= x;
endmodule
