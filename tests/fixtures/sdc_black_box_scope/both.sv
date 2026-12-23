// Two crossings, a -> s and b -> t: a drives the top-level u_bb's A, b the
// A of the copy in generate block g. bbcell is not defined (a black box).
module top(input logic ca, cb, d, e, output logic q, r, y, z);
  logic a, s, b, t;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  always_ff @(posedge ca) b <= e;
  always_ff @(posedge cb) t <= b;
  assign q = s;
  assign r = t;
  bbcell u_bb (.A(a), .Y(y));
  if (1) begin : g
    bbcell u_bb (.A(b), .Y(z));
  end
endmodule
