// p in top is a leaf; p in w is another module, and s in each a third one.
module sub(input logic ck, d, output logic q);
  logic dv, r;
  always_ff @(posedge ck) dv <= ~dv;
  always_ff @(posedge dv) r <= d;
  always_ff @(posedge ck) q <= r;
endmodule
module leaf(input logic ck, d, output logic q, sq);
  logic div, r;
  always_ff @(posedge ck) div <= ~div;
  always_ff @(posedge div) r <= d;
  always_ff @(posedge ck) q <= r;
  sub s (.ck(ck), .d(d), .q(sq));
endmodule
module other(input logic ck, d, output logic q, sq);
  logic div, r;
  always_ff @(posedge ck) div <= div ^ d;
  always_ff @(posedge div) r <= d;
  always_ff @(posedge ck) q <= r;
  sub s (.ck(ck), .d(d), .q(sq));
endmodule
module w(input logic ck, d, output logic q, sq);
  other p (.ck(ck), .d(d), .q(q), .sq(sq));
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, sq);
  leaf p (.ck(ca), .d(d[0]), .q(q[0]), .sq(sq[0]));
  w x (.ck(ca), .d(d[1]), .q(q[1]), .sq(sq[1]));
endmodule
