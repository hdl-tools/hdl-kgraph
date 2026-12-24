// #515: u only wires d to q: the crossing into y passes both of its pins,
// the one into z neither.
module pass(input logic d, output logic q);
  assign q = d;
endmodule

module top(input logic ca, cb, d, output logic y, z);
  logic a_q, m;
  always_ff @(posedge ca) a_q <= d;
  pass u (.d(a_q), .q(m));
  always_ff @(posedge cb) y <= m;
  always_ff @(posedge cb) z <= a_q;
endmodule
