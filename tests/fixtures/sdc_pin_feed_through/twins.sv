// #518: a_q (ca) enters u by two pins on one net and leaves it by q; v reads
// one of its two by a nested instance, and ignores the other.
module inner(input logic z, output logic o);
  assign o = ~z;
endmodule

module both(input logic d, e, output logic q);
  assign q = d ^ e;
endmodule

module one(input logic d, e, output logic q);
  assign q = ~d;
endmodule

module nest(input logic d, e, output logic q);
  inner i (.z(d), .o(q));
endmodule

module top(input logic ca, cb, d, output logic y, z, n);
  logic a_q, m, k, j, w, x, v2;
  always_ff @(posedge ca) a_q <= d;
  both u (.d(a_q), .e(a_q), .q(m));
  one v (.d(a_q), .e(a_q), .q(k));
  nest t (.d(a_q), .e(a_q), .q(j));
  assign w = ~m;
  assign x = ~k;
  assign v2 = ~j;
  always_ff @(posedge cb) y <= w;
  always_ff @(posedge cb) z <= x;
  always_ff @(posedge cb) n <= v2;
endmodule
