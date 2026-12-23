// A crossing inside a module whose black box reads it: the copies g1.u, g2.u
// and the plain w.
module leaf(input logic ca, cb, d, output logic q, y);
  logic a;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) q <= a;
  bbcell bb (.A(a), .Y(y));
endmodule
module top(input logic ca, cb, d, output logic q1, q2, q3, y1, y2, y3);
  if (1) begin : g1
    leaf u (.ca, .cb, .d, .q(q1), .y(y1));
  end
  if (1) begin : g2
    leaf u (.ca, .cb, .d, .q(q2), .y(y2));
  end
  leaf w (.ca, .cb, .d, .q(q3), .y(y3));
endmodule
